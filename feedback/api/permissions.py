"""DRF permission classes mapping to the role permissions (run_pipeline, manage_actions)."""
from __future__ import annotations

from rest_framework import permissions


class HasPerm(permissions.BasePermission):
    perm = ""

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.has_perm(self.perm))


class CanRunPipeline(HasPerm):
    perm = "feedback.run_pipeline"


class CanManage(HasPerm):
    perm = "feedback.manage_actions"
