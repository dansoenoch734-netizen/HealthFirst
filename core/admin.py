from django.contrib import admin
from .models import Client, Caregiver, Assignment, FinancialTransaction, Schedule, Attendance
from .models import FinancialTransaction
# Register your existing models
admin.site.register(Client)
admin.site.register(Caregiver)
admin.site.register(Assignment)

# Add the new ones we just modified
admin.site.register(Schedule)
admin.site.register(Attendance)



@admin.register(FinancialTransaction)
class FinancialTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "transaction_date",
        "direction",
        "channel",
        "category",
        "currency",
        "gross_amount",
        "charge_amount",
        "reference_id",
        "client",
        "caregiver",
    )
    list_filter = ("direction", "channel", "category", "currency")
    search_fields = ("reference_id", "description", "client__full_name", "caregiver__full_name")
