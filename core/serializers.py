from rest_framework import serializers
from .models import Client, Caregiver, Assignment, Schedule


class ClientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Client
        fields = [
            'id',
            'full_name',
            'phone_number',
            'residential_address',
            'residence_lat',
            'residence_lng',
            'geofence_radius_m',
            'emergency_contact_name',
            'emergency_contact_phone',
        ]


class CaregiverSerializer(serializers.ModelSerializer):
    class Meta:
        model = Caregiver
        fields = ['id', 'full_name', 'phone_number']


class AssignmentSerializer(serializers.ModelSerializer):
    # We nest the Client and Caregiver serializers so the app gets the actual names and details, not just ID numbers
    client = ClientSerializer(read_only=True)
    caregiver = CaregiverSerializer(read_only=True)

    class Meta:
        model = Assignment
        fields = ['id', 'client', 'caregiver', 'service_type']


class ScheduleSerializer(serializers.ModelSerializer):
    # We nest the Assignment serializer to pull in all the client/caregiver info automatically
    assignment = AssignmentSerializer(read_only=True)

    class Meta:
        model = Schedule
        fields = [
            'id',
            'assignment',
            'shift_type',
            'start_date',
            'end_date',
            'daily_start_time',
            'daily_end_time',
            'status',
        ]