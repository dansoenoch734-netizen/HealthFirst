from django.urls import path
from rest_framework.authtoken.views import obtain_auth_token
from . import views

urlpatterns = [
    # Dashboard
    path('', views.dashboard, name='dashboard'),

    # Client Management
    path('clients/', views.clients, name='clients'),
    path('clients/add/', views.add_client, name='add_client'),
    path('clients/<int:client_id>/', views.client_profile, name='client_profile'),
    path('clients/<int:client_id>/edit/', views.edit_client, name='edit_client'),
    path('clients/<int:client_id>/delete/', views.delete_client, name='delete_client'),

    # Caregiver Management
    path('caregivers/', views.caregivers, name='caregivers'),
    path('caregivers/add/', views.add_caregiver, name='add_caregiver'),
    path('caregivers/<int:caregiver_id>/', views.caregiver_profile, name='caregiver_profile'),
    path('caregivers/<int:caregiver_id>/edit/', views.edit_caregiver, name='edit_caregiver'),
    path('caregivers/<int:caregiver_id>/delete/', views.delete_caregiver, name='delete_caregiver'),

    # Assignment Management
    path('assignments/', views.assignments, name='assignments'),
    path('assignments/add/', views.add_assignment, name='add_assignment'),
    path('assignments/<int:assignment_id>/edit/', views.edit_assignment, name='edit_assignment'),
    path('assignments/<int:assignment_id>/status/', views.update_assignment_status, name='update_assignment_status'),
    path('assignments/<int:assignment_id>/cancel/', views.cancel_assignment, name='cancel_assignment'),

    # Scheduling Management
    path('schedules/', views.schedules, name='schedules'),
    path('schedules/add/', views.add_schedule, name='add_schedule'),
    path('schedules/<int:schedule_id>/edit/', views.edit_schedule, name='edit_schedule'),
    path('schedules/<int:schedule_id>/cancel/', views.cancel_schedule, name='cancel_schedule'),
    path('schedules/<int:schedule_id>/delete/', views.delete_schedule, name='delete_schedule'),
    path('schedules/exports/csv/', views.export_schedules_csv, name='export_schedules_csv'),

    # Attendance Management
    path('attendance/', views.attendance_list, name='attendance_list'),
    path('attendance/check-in/<int:schedule_id>/', views.check_in, name='check_in'),
    path('attendance/check-out/<int:attendance_id>/', views.check_out, name='check_out'),

    # Care Reports Management
    path('reports/', views.care_report_list, name='care_report_list'),
    path('reports/create/<int:attendance_id>/', views.create_care_report, name='create_care_report'),
    path('reports/<int:report_id>/', views.view_care_report, name='view_care_report'),
    path('reports/<int:report_id>/edit/', views.edit_care_report, name='edit_care_report'),
    path('reports/<int:report_id>/delete/', views.delete_care_report, name='delete_care_report'),
    path('reports/<int:report_id>/pdf/', views.export_report_pdf, name='export_report_pdf'),

    # Settings Management
    path('settings/', views.settings_view, name='settings'),
    path('settings/security/', views.security_settings, name='security_settings'),

    # WebAuthn
    path("webauthn/register/begin/", views.passkey_register_begin, name="passkey_register_begin"),
    path("webauthn/register/complete/", views.passkey_register_complete, name="passkey_register_complete"),
    path("webauthn/login/begin/", views.passkey_login_begin, name="passkey_login_begin"),
    path("webauthn/login/complete/", views.passkey_login_complete, name="passkey_login_complete"),
    path("webauthn/auth/begin/", views.passkey_auth_begin, name="passkey_auth_begin"),
    path("webauthn/auth/complete/", views.passkey_auth_complete, name="passkey_auth_complete"),

    # --- API ROUTES (For Mobile App) ---
    path('api/login/', obtain_auth_token, name='api_login'),
    path('api/schedules/upcoming/', views.api_upcoming_schedules, name='api_upcoming_schedules'),
    path('api/schedules/caregiver/<int:caregiver_id>/', views.api_caregiver_schedules, name='api_caregiver_schedules'),
    path('api/attendance/check-in/<int:schedule_id>/', views.api_check_in, name='api_check_in'),
    path('api/attendance/check-out/<int:schedule_id>/', views.api_check_out, name='api_check_out'),
    path('api/attendance/history/<int:caregiver_id>/', views.api_caregiver_history, name='api_caregiver_history'),
    path('api/caregiver/me/', views.api_current_caregiver, name='api_current_caregiver'),
    path(
    "api/care-reports/create/<int:attendance_id>/",
    views.api_create_care_report,
    name="api_create_care_report",
),
path("finance/", views.finance_dashboard, name="finance_dashboard"),
    path("finance/<int:tx_id>/delete/", views.delete_financial_transaction, name="delete_financial_transaction"),
    path("finance/export/csv/", views.export_finance_csv, name="export_finance_csv"),
    path("finance/transfer/", views.internal_channel_transfer, name="internal_channel_transfer"),
    path("api/caregiver/<int:caregiver_id>/payments/", views.api_caregiver_payments, name="api_caregiver_payments"),
]