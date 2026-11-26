import json
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET
from rest_framework.authtoken.models import Token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from .models import Schedule, Attendance, Caregiver


# ==========================================
# HELPER FUNCTIONS
# ==========================================
def get_user_from_token(request):
    """Verify the Token header and return the logged-in User object."""
    auth_header = request.headers.get('Authorization')
    if not auth_header or not auth_header.startswith('Token '):
        return None
    try:
        token_key = auth_header.split(' ')[1]
        return Token.objects.get(key=token_key).user
    except (Token.DoesNotExist, IndexError):
        return None


def _clean_coord(value):
    """Helper to clean GPS coordinates from JSON payload."""
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _resolve_caregiver(user):
    """Find the Caregiver linked to the user, falling back to the first record."""
    return (
        Caregiver.objects.filter(user=user).first()
        or Caregiver.objects.first()
    )


# ==========================================
# API ENDPOINTS
# ==========================================
@require_GET
def api_active_schedule(request):
    """Fetches the nearest active/scheduled 15-day shift block for the caregiver."""
    user = get_user_from_token(request)
    if not user:
        return JsonResponse({'error': 'Unauthorized'}, status=401)

    caregiver = _resolve_caregiver(user)
    if not caregiver:
        return JsonResponse({}, status=404)

    today = timezone.localdate()
    schedule = (
        Schedule.objects.filter(
            assignment__caregiver=caregiver,
            status__in=('Active', 'Scheduled'),
            end_date__gte=today,
        )
        .select_related('assignment__client')
        .order_by('start_date', 'daily_start_time')
        .first()
    )

    if not schedule:
        return JsonResponse({}, status=404)

    attendance = Attendance.objects.filter(
        schedule=schedule, date=today
    ).first()

    return JsonResponse({
        'schedule': {
            'id': schedule.id,
            'shift_type': schedule.shift_type,
            'start_date': str(schedule.start_date),
            'end_date': str(schedule.end_date),
            'daily_start_time': (
                schedule.daily_start_time.strftime('%H:%M')
                if schedule.daily_start_time
                else None
            ),
            'daily_end_time': (
                schedule.daily_end_time.strftime('%H:%M')
                if schedule.daily_end_time
                else None
            ),
            'assignment': {
                'client': {'full_name': schedule.assignment.client.full_name}
            },
        },
        'attendance_id': attendance.id if attendance else None,
    })


@require_GET
def api_attendance_history(request):
    """Fetches recent daily attendance records for the caregiver."""
    user = get_user_from_token(request)
    if not user:
        return JsonResponse({'error': 'Unauthorized'}, status=401)

    caregiver = _resolve_caregiver(user)
    if not caregiver:
        return JsonResponse([], safe=False)

    history = (
        Attendance.objects.filter(schedule__assignment__caregiver=caregiver)
        .select_related('schedule__assignment__client')
        .order_by('-date', '-check_in_time')[:30]
    )

    data = [
        {
            'id': h.id,
            'date': str(h.date),
            'client_name': h.schedule.assignment.client.full_name,
            'shift_type': h.schedule.shift_type,
            'check_in_time': (
                timezone.localtime(h.check_in_time).strftime('%I:%M %p')
                if h.check_in_time
                else None
            ),
            'check_out_time': (
                timezone.localtime(h.check_out_time).strftime('%I:%M %p')
                if h.check_out_time
                else None
            ),
        }
        for h in history
    ]

    return JsonResponse(data, safe=False)


@csrf_exempt
@require_POST
def api_check_in(request, schedule_id):
    """Records daily GPS check-in for a shift block."""
    user = get_user_from_token(request)
    if not user:
        return JsonResponse({'error': 'Unauthorized'}, status=401)

    schedule = get_object_or_404(Schedule, id=schedule_id)

    if schedule.status in ('Cancelled', 'Completed'):
        return JsonResponse(
            {'error': f'Cannot check in. Shift is {schedule.status}.'},
            status=400,
        )

    today = timezone.localdate()
    attendance, _ = Attendance.objects.get_or_create(
        schedule=schedule,
        date=today,
    )

    if attendance.check_in_time:
        return JsonResponse({'error': 'Already checked in today.'}, status=400)

    try:
        data = json.loads(request.body)
        attendance.check_in_time = timezone.now()
        attendance.check_in_lat = _clean_coord(data.get('latitude'))
        attendance.check_in_lng = _clean_coord(data.get('longitude'))
        attendance.status = 'Present'
        attendance.notes = (data.get('notes') or '').strip()
        attendance.save()

        return JsonResponse({
            'status': 'success',
            'attendance_id': attendance.id,
        })
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)


@csrf_exempt
@require_POST
def api_check_out(request, schedule_id):
    """Records daily GPS check-out and marks shift Completed on final day."""
    user = get_user_from_token(request)
    if not user:
        return JsonResponse({'error': 'Unauthorized'}, status=401)

    schedule = get_object_or_404(Schedule, id=schedule_id)
    today = timezone.localdate()

    attendance = get_object_or_404(Attendance, schedule=schedule, date=today)

    if not attendance.check_in_time:
        return JsonResponse(
            {'error': 'Cannot check out. No check-in recorded today.'},
            status=400,
        )

    if attendance.check_out_time:
        return JsonResponse({'error': 'Already checked out today.'}, status=400)

    try:
        data = json.loads(request.body)
        lat = _clean_coord(data.get('latitude'))
        lng = _clean_coord(data.get('longitude'))

        attendance.check_out_time = timezone.now()
        if lat is not None and lng is not None:
            attendance.check_out_lat = lat
            attendance.check_out_lng = lng
        attendance.save()

        if not schedule.end_date or today >= schedule.end_date:
            schedule.status = 'Completed'
            schedule.save(update_fields=['status'])

        return JsonResponse({'status': 'success', 'message': 'Checked out successfully.'})
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)