"""Server-rendered management UI. Like the API, these views delegate all rules to feedback.services.

One module per area; the names used by feedback/web/urls.py are re-exported explicitly below.
"""
from .actions import action_create, action_detail, action_list, action_suggest, action_update
from .alerts import alert_detail, alert_list, alert_review, detect_alerts
from .dashboard import dashboard
from .evaluation import adjudicate, label_next
from .grouping import grouping_decide, grouping_review
from .imports import import_detail, import_list
from .issues import issue_detail, issue_list, issue_status
from .jobs import job_detail, job_list, job_update
from .messages import message_correct, message_detail, message_list, run_analysis
from .review import (cluster_change, cluster_create, cluster_detail, cluster_list, discovery, message_close_review,
                     observation_decide, observation_queue, trend_run_detail, trend_run_detect, trend_runs)

__all__ = [
    "action_create", "action_detail", "action_list", "action_suggest", "action_update",
    "alert_detail", "alert_list", "alert_review", "detect_alerts",
    "dashboard",
    "adjudicate", "label_next",
    "grouping_decide", "grouping_review",
    "import_detail", "import_list",
    "issue_detail", "issue_list", "issue_status",
    "job_detail", "job_list", "job_update",
    "message_correct", "message_detail", "message_list", "run_analysis",
    "cluster_change", "cluster_create", "cluster_detail", "cluster_list", "discovery", "message_close_review",
    "observation_decide", "observation_queue", "trend_run_detail", "trend_run_detect", "trend_runs",
]
