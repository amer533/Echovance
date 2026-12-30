"""R8: each observation keeps its own effective accepted evidence, independent of the shared bucket mention.

Backfill is limited to what is exactly known: an observation still accepted by the AUTOMATIC policy contributes the
model's quote (that is what acceptance stored for it). Human-accepted rows are left empty (unknown): their reviewed
quote was only written to the shared mention, which another supporter may have overwritten, so it is not
reconstructed. Reverse: the fields are dropped; nothing else changes.
"""
from django.db import migrations, models
from django.db.models import F


def backfill_automatic(apps, schema_editor):
    Observation = apps.get_model("feedback", "ExtractionObservation")
    Observation.objects.filter(decision="accepted", decision_source="auto", evidence_start__isnull=False,
                               evidence_end__isnull=False).update(
        accepted_evidence_text=F("evidence_text"), accepted_evidence_start=F("evidence_start"),
        accepted_evidence_end=F("evidence_end"))


class Migration(migrations.Migration):

    dependencies = [
        ("feedback", "0012_review_fixes_shared_mention_alert_fingerprint"),
    ]

    operations = [
        migrations.AddField(
            model_name="extractionobservation",
            name="accepted_evidence_text",
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.AddField(
            model_name="extractionobservation",
            name="accepted_evidence_start",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="extractionobservation",
            name="accepted_evidence_end",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_automatic, migrations.RunPython.noop),
    ]
