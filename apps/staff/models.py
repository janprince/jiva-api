"""
Staff access to the portal. Having an account is not enough: an account needs
a role assignment. A role can be limited to one centre (a centre leader sees
only their centre).

What each role may do is decided in code, next to the features, rather than in
a permissions table.
"""

from django.db import models

from apps.community.models import Centre
from apps.core.models import Model
from apps.identity.models import Account


class Role(Model):
    code = models.CharField(max_length=40, unique=True, help_text="Upper-case, e.g. ADMINISTRATOR.")
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        db_table = "role"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class RoleAssignment(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="role_assignments")
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="assignments")
    centre = models.ForeignKey(Centre, on_delete=models.CASCADE, null=True, blank=True, related_name="role_assignments")
    granted_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "role_assignment"
        constraints = [
            models.UniqueConstraint(
                fields=["account", "role", "centre"], nulls_distinct=False, name="role_assignment_once"
            ),
        ]


class AuditLog(Model):
    """Append-only record of every change staff make through the API: who,
    what, the values before and after, and from where. `created_at` is when."""

    actor = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.CharField(max_length=60, help_text="e.g. person.update, membership.grant.")
    target_type = models.CharField(max_length=60, help_text="The table changed, e.g. person.")
    target_id = models.UUIDField(null=True, blank=True)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        db_table = "audit_log"
        indexes = [
            models.Index(fields=["target_type", "target_id", "-created_at"], name="audit_log_by_target"),
            models.Index(fields=["actor", "-created_at"], name="audit_log_by_actor"),
        ]
