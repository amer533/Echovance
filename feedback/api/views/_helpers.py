"""Error response helper shared by the API views."""
from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response


def _error(exc, code=status.HTTP_400_BAD_REQUEST):
    return Response({"detail": str(exc)}, status=code)
