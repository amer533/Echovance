# Temporal evaluation cohorts

These manifests define reproducible weekly samples of historical customer-support conversations for trend evaluation. The base cohort contains 500 thread roots across four seven-day windows ending December 1, 2017. Expansion folders contain additional non-overlapping slices. Development and held-out evaluation IDs are excluded. The files contain selection metadata and message identifiers, not message text. They are evaluation inputs, not evidence of model accuracy or validated trends.

See [the cohort generator](../scripts/temporal_cohort.py) and [the technical guide](../GUIDE.md).
