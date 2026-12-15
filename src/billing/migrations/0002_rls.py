from django.db import migrations

from core.rls import tenant_policy

TABLES = [
    "billing_numbersequence",
    "billing_billingitem",
    "billing_invoice",
    "billing_invoiceline",
    "billing_payment",
    "billing_allocation",
    "billing_creditnote",
    "billing_cashup",
    "billing_practicebanking",
    "billing_gatewayaccount",
    "billing_onlinepayment",
]


class Migration(migrations.Migration):
    dependencies = [("billing", "0001_initial")]
    operations = [tenant_policy(t) for t in TABLES]
