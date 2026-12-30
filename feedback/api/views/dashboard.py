"""Dashboard summary for one data scope."""
from __future__ import annotations

from rest_framework.response import Response
from rest_framework.views import APIView

from feedback.services import stats

from .. import serializers as s


class DashboardSummaryView(APIView):
    def get(self, request):
        scope = stats.clean_scope(request.query_params.get("scope"))
        o = stats.overview(scope)
        lo, hi = o["date_range"]
        return Response({
            "scope": scope, "provenance": o["provenance"],
            "analysed_in_scope": o["analysed_in_scope"], "alerts_stale": o["alerts_stale"],
            "alerts_legacy": o["alerts_legacy"], "jobs_open": o["jobs_open"],
            "grouping_suggestions_pending": o["grouping_suggestions_pending"],
            "messages_total": o["messages_total"], "customer_roots": o["customer_roots"],
            "agent_replies": o["agent_replies"], "customer_followups": o["customer_followups"],
            "analysis_status": o["analysis_status"], "message_types": o["message_types"],
            "current_analyses_mock": o["current_analyses_mock"], "current_analyses_real": o["current_analyses_real"],
            "issues_with_mentions": o["issues_with_mentions"], "categories": o["categories"],
            "top_issues": s.IssueSerializer(o["top_issues"], many=True).data,
            "alerts_open": o["alerts_open"], "alerts_total": o["alerts_total"], "actions": o["actions"],
            "data_from": lo, "data_to": hi,
            "weekly_trend": [{"start": w["start"], "end": w["end"], "count": w["count"],
                              "analysed_volume": w["volume"]} for w in stats.overall_weekly_trend(scope=scope)],
        })
