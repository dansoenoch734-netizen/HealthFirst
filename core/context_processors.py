from datetime import timedelta
from django.utils import timezone
from .models import CareReport, Schedule


def agency_alerts(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}

    today = timezone.localdate()
    cutoff = timezone.localtime() - timedelta(minutes=30)
    missed_checkins = 0
    if cutoff.date() == today:
        missed_checkins = Schedule.objects.filter(
            start_date__lte=today,
            end_date__gte=today,
            daily_start_time__lt=cutoff.time(),
            status__in=("Active", "Scheduled"),
            attendances__isnull=True,
        ).count()

    escalation_count = CareReport.objects.filter(issues_reported=True).count()

    return {
        "nav_missed_checkins": missed_checkins,
        "nav_escalation_count": escalation_count,
    }