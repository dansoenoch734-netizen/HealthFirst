from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class Client(models.Model):

    GENDER_CHOICES = [
        ('Male', 'Male'),
        ('Female', 'Female'),
        ('Other', 'Other'),
    ]

    SERVICE_CHOICES = [
        ('Elderly Care', 'Elderly Care'),
        ('Personal Care', 'Personal Care'),
        ('Disability Support', 'Disability Support'),
        ('Post-Surgery Care', 'Post-Surgery Care'),
        ('General Home Care', 'General Home Care'),
    ]

    full_name = models.CharField(max_length=150)
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES)
    phone_number = models.CharField(max_length=20)
    residential_address = models.TextField()
    residence_lat = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        help_text="Registered client residence latitude",
    )
    residence_lng = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        help_text="Registered client residence longitude",
    )
    geofence_radius_m = models.PositiveIntegerField(
        default=150,
        help_text="Allowed check-in radius in meters around the client's residence",
    )
    emergency_contact_name = models.CharField(max_length=150)
    emergency_contact_phone = models.CharField(max_length=20)
    emergency_contact_relationship = models.CharField(max_length=50)
    medical_conditions = models.TextField(blank=True)
    care_requirements = models.TextField()
    service_required = models.CharField(max_length=50, choices=SERVICE_CHOICES)
    registration_date = models.DateField(auto_now_add=True)

    def __str__(self):
        return self.full_name


class Caregiver(models.Model):

    GENDER_CHOICES = [
        ('Male', 'Male'),
        ('Female', 'Female'),
        ('Other', 'Other'),
    ]

    STATUS_AVAILABLE = 'Available'
    STATUS_ASSIGNED  = 'Assigned'
    STATUS_ON_LEAVE  = 'On Leave'
    STATUS_INACTIVE  = 'Inactive'

    STATUS_CHOICES = [
        (STATUS_AVAILABLE, 'Available'),
        (STATUS_ASSIGNED,  'Assigned'),
        (STATUS_ON_LEAVE,  'On Leave'),
        (STATUS_INACTIVE,  'Inactive'),
    ]

    EMPLOYMENT_STATUS_CHOICES = STATUS_CHOICES

    user = models.OneToOneField(User, on_delete=models.CASCADE, null=True, blank=True)
    full_name = models.CharField(max_length=150)
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES)
    phone_number = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    residential_address = models.TextField()
    emergency_contact_name = models.CharField(max_length=150)
    emergency_contact_phone = models.CharField(max_length=20)
    qualifications = models.TextField()
    years_of_experience = models.PositiveIntegerField(default=0)
    employment_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_AVAILABLE,
    )
    registration_date = models.DateField(auto_now_add=True)

    def __str__(self):
        return self.full_name


class Assignment(models.Model):

    STATUS_PENDING   = 'Pending'
    STATUS_ACTIVE    = 'Active'
    STATUS_COMPLETED = 'Completed'
    STATUS_CANCELLED = 'Cancelled'

    STATUS_CHOICES = [
        (STATUS_PENDING,   'Pending'),
        (STATUS_ACTIVE,    'Active'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name='assignments',
    )
    caregiver = models.ForeignKey(
        Caregiver,
        on_delete=models.PROTECT,
        related_name='assignments',
    )
    service_type = models.CharField(max_length=100)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.client.full_name} - {self.caregiver.full_name}"


class Schedule(models.Model):
    SHIFT_TYPES = (
        ('Live-in', 'Live-in'),
        ('Live-out', 'Live-out'),
    )
    assignment = models.ForeignKey(
        'Assignment',
        on_delete=models.CASCADE,
        related_name='schedules',
    )
    shift_type = models.CharField(max_length=20, choices=SHIFT_TYPES, default='Live-out')

    start_date = models.DateField(null=True)
    end_date = models.DateField(null=True)

    daily_start_time = models.TimeField(null=True)
    daily_end_time = models.TimeField(null=True)

    status = models.CharField(max_length=20, default='Active')

    def __str__(self):
        return f"{self.assignment.client.full_name} ({self.shift_type})"


class Attendance(models.Model):

    STATUS_PENDING = 'Pending'
    STATUS_PRESENT = 'Present'
    STATUS_LATE    = 'Late'
    STATUS_MISSED  = 'Missed'

    ATTENDANCE_STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_PRESENT, 'Present'),
        (STATUS_LATE,    'Late'),
        (STATUS_MISSED,  'Missed'),
    ]

    VERIFICATION_CHOICES = [
        ("Verified", "Verified On-Site"),
        ("Off-Site", "Location Mismatch (Off-Site)"),
        ("Low Accuracy", "Insufficient GPS Accuracy"),
        ("Unverified", "Unverified (Missing Coordinates)"),
    ]

    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='attendances',
    )
    date = models.DateField(default=timezone.localdate)

    check_in_time = models.DateTimeField(null=True, blank=True)
    check_in_lat = models.FloatField(null=True, blank=True)
    check_in_lng = models.FloatField(null=True, blank=True)
    check_in_accuracy_m = models.FloatField(
        null=True,
        blank=True,
        help_text="Reported horizontal GPS accuracy in meters at check-in",
    )
    check_in_distance_m = models.FloatField(
        null=True,
        blank=True,
        help_text="Calculated distance in meters from client residence at check-in",
    )
    check_in_verification_status = models.CharField(
        max_length=20,
        choices=VERIFICATION_CHOICES,
        default="Unverified",
    )

    check_out_time = models.DateTimeField(null=True, blank=True)
    check_out_lat = models.FloatField(null=True, blank=True)
    check_out_lng = models.FloatField(null=True, blank=True)
    check_out_accuracy_m = models.FloatField(
        null=True,
        blank=True,
        help_text="Reported horizontal GPS accuracy in meters at check-out",
    )

    status = models.CharField(
        max_length=20,
        choices=ATTENDANCE_STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    notes = models.TextField(blank=True, null=True)

    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["schedule", "date"],
                name="unique_attendance_per_schedule_day",
            )
        ]

    def __str__(self):
        return (
            f"Attendance for {self.schedule.assignment.caregiver.full_name} "
            f"on {self.date}"
        )


class CareReport(models.Model):

    CONDITION_EXCELLENT       = 'Excellent'
    CONDITION_GOOD            = 'Good'
    CONDITION_FAIR            = 'Fair'
    CONDITION_POOR            = 'Poor'
    CONDITION_NEEDS_ATTENTION = 'Needs Attention'

    CONDITION_CHOICES = [
        (CONDITION_EXCELLENT,       'Excellent'),
        (CONDITION_GOOD,            'Good'),
        (CONDITION_FAIR,            'Fair'),
        (CONDITION_POOR,            'Poor'),
        (CONDITION_NEEDS_ATTENTION, 'Needs Attention'),
    ]

    attendance = models.OneToOneField(
        Attendance,
        on_delete=models.CASCADE,
        related_name='care_report',
    )

    tasks_completed = models.TextField(
        help_text="List the tasks completed (e.g., Medication, Bathing, Meal Prep)"
    )
    client_condition = models.CharField(
        max_length=20,
        choices=CONDITION_CHOICES,
        default=CONDITION_GOOD,
    )
    caregiver_notes = models.TextField(
        blank=True,
        null=True,
        help_text="Detailed observations or shift notes",
    )
    issues_reported = models.BooleanField(
        default=False,
        help_text="Check if an administrator needs to intervene",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return (
            f"Report: {self.attendance.schedule.assignment.client.full_name} "
            f"({self.created_at.date()})"
        )


class UserPasskey(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='passkey')
    credential_id = models.CharField(max_length=255, unique=True)
    public_key = models.BinaryField()
    sign_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Passkey for {self.user.username}"


class FinancialTransaction(models.Model):
    DIRECTION_INFLOW = "Inflow"
    DIRECTION_OUTFLOW = "Outflow"

    DIRECTION_CHOICES = [
        (DIRECTION_INFLOW, "Money In (Inflow)"),
        (DIRECTION_OUTFLOW, "Money Out (Outflow)"),
    ]

    CHANNEL_MOMO = "MoMo"
    CHANNEL_BANK = "Bank"

    CHANNEL_CHOICES = [
        (CHANNEL_MOMO, "Mobile Money (MoMo)"),
        (CHANNEL_BANK, "Bank Transfer / Deposit"),
    ]

    CATEGORY_CHOICES = [
        ("Client Payment", "Client Payment / Retainer"),
        ("Caregiver Payout", "Caregiver Salary / Payout"),
        ("Agency Operations", "Agency Operations / Logistics"),
        ("Equipment & Supplies", "Equipment & Medical Supplies"),
        ("Internal Transfer", "Internal Channel Transfer (MoMo ↔ Bank)"),
        ("Refund", "Client Refund"),
        ("Other", "Other"),
    ]

    direction = models.CharField(
        max_length=10,
        choices=DIRECTION_CHOICES,
        default=DIRECTION_INFLOW,
    )
    channel = models.CharField(
        max_length=10,
        choices=CHANNEL_CHOICES,
        default=CHANNEL_MOMO,
    )
    category = models.CharField(
        max_length=40,
        choices=CATEGORY_CHOICES,
        default="Client Payment",
    )
    currency = models.CharField(
        max_length=10,
        default="GHS",
        help_text="Currency code (e.g., GHS, USD)",
    )
    gross_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Principal amount before transaction charges",
    )
    charge_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="MoMo fee, E-Levy, or Bank transfer charge",
    )
    reference_id = models.CharField(
        max_length=100,
        blank=True,
        help_text="MoMo Transaction ID or Bank Reference Number",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="financial_transactions",
    )
    caregiver = models.ForeignKey(
        Caregiver,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="financial_transactions",
    )
    description = models.TextField(blank=True)
    transaction_date = models.DateField(default=timezone.localdate)
    recorded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-created_at"]

    @property
    def total_impact(self) -> Decimal:
        """
        Net effect on the agency's MoMo/Bank balance:
        - Inflow adds (gross_amount - charge_amount) if fees are deducted on receipt,
          or gross_amount if charges are 0.
        - Outflow deducts (gross_amount + charge_amount).
        """
        if self.direction == self.DIRECTION_INFLOW:
            return self.gross_amount - self.charge_amount
        return self.gross_amount + self.charge_amount

    def __str__(self):
        return (
            f"[{self.direction} · {self.channel}] "
            f"{self.currency} {self.gross_amount} "
            f"(Charge: {self.charge_amount}) on {self.transaction_date}"
        )