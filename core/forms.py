from django import forms
from .models import Assignment, Caregiver, Client, Schedule


class ScheduleForm(forms.ModelForm):
    class Meta:
        model = Schedule
        fields = "__all__"
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "end_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "daily_start_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "daily_end_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "start_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "end_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
        }


class ClientForm(forms.ModelForm):
    class Meta:
        model = Client
        fields = [
            "full_name",
            "date_of_birth",
            "gender",
            "phone_number",
            "residential_address",
            "residence_lat",
            "residence_lng",
            "geofence_radius_m",
            "emergency_contact_name",
            "emergency_contact_phone",
            "emergency_contact_relationship",
            "medical_conditions",
            "care_requirements",
            "service_required",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "residence_lat": forms.NumberInput(
                attrs={"step": "0.000001", "id": "id_residence_lat", "class": "form-control"}
            ),
            "residence_lng": forms.NumberInput(
                attrs={"step": "0.000001", "id": "id_residence_lng", "class": "form-control"}
            ),
            "geofence_radius_m": forms.NumberInput(
                attrs={"min": "25", "max": "2000", "class": "form-control"}
            ),
        }