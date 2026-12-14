"""Databricks Genie: REST client, conversations, answer mapping and the Genie
space for each Power BI model.

Dependency rule: this package may use only the platform-neutral answer types
of ``semabridge.ai.analyst`` -- never the Ask AI service, registry, routing,
access or token code. The adapter (``target_backends.databricks.ai_platform``)
connects it to Ask AI; the deploy screen uses the space builder and sync
directly. Genie API shapes are UNCONFIRMED until the probe runs (client,
mapper, space builder).
"""
