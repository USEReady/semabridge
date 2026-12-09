"""Baseline: control-plane schema as originally created by ``Base.metadata.create_all``.

Tables that already exist (legacy unversioned databases) are left untouched.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-09

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_baseline"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create-if-missing so legacy create_all databases (possibly partial) are adopted in place.
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if 'sb_ai_providers' not in existing:
        op.create_table('sb_ai_providers',
        sa.Column('provider_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('provider_kind', sa.String(length=48), nullable=False),
        sa.Column('display_name', sa.String(length=160), nullable=False),
        sa.Column('model_name', sa.String(length=128), nullable=False),
        sa.Column('endpoint_url', sa.Text(), nullable=False),
        sa.Column('encrypted_api_key', sa.Text(), nullable=False),
        sa.Column('is_default', sa.Boolean(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('provider_id')
        )
        op.create_index(op.f('ix_sb_ai_providers_tenant_id'), 'sb_ai_providers', ['tenant_id'], unique=False)
    if 'sb_audit_events' not in existing:
        op.create_table('sb_audit_events',
        sa.Column('audit_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('actor', sa.String(length=128), nullable=False),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('object_type', sa.String(length=48), nullable=False),
        sa.Column('object_id', sa.String(length=128), nullable=False),
        sa.Column('diff_json', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('audit_id')
        )
        op.create_index('ix_audit_proj_created', 'sb_audit_events', ['project_id', 'created_at'], unique=False)
        op.create_index(op.f('ix_sb_audit_events_actor'), 'sb_audit_events', ['actor'], unique=False)
        op.create_index(op.f('ix_sb_audit_events_project_id'), 'sb_audit_events', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_audit_events_tenant_id'), 'sb_audit_events', ['tenant_id'], unique=False)
    if 'sb_canonical_metrics' not in existing:
        op.create_table('sb_canonical_metrics',
        sa.Column('metric_id', sa.String(length=128), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('label', sa.String(length=160), nullable=False),
        sa.Column('canonical_expr_hash', sa.String(length=64), nullable=False),
        sa.Column('source_project_id', sa.String(length=64), nullable=False),
        sa.Column('promoted_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('metric_id')
        )
        op.create_index(op.f('ix_sb_canonical_metrics_tenant_id'), 'sb_canonical_metrics', ['tenant_id'], unique=False)
    if 'sb_drift_events' not in existing:
        op.create_table('sb_drift_events',
        sa.Column('event_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('direction', sa.String(length=24), nullable=False),
        sa.Column('severity', sa.String(length=24), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('details_json', sa.Text(), nullable=False),
        sa.Column('alert_sent', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('event_id')
        )
        op.create_index(op.f('ix_sb_drift_events_project_id'), 'sb_drift_events', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_drift_events_tenant_id'), 'sb_drift_events', ['tenant_id'], unique=False)
    if 'sb_drift_schedules' not in existing:
        op.create_table('sb_drift_schedules',
        sa.Column('schedule_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('cron_expr', sa.String(length=64), nullable=False),
        sa.Column('direction', sa.String(length=24), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('webhook_url', sa.Text(), nullable=False),
        sa.Column('slack_webhook_url', sa.Text(), nullable=False),
        sa.Column('email_to', sa.String(length=255), nullable=False),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('schedule_id')
        )
        op.create_index(op.f('ix_sb_drift_schedules_project_id'), 'sb_drift_schedules', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_drift_schedules_tenant_id'), 'sb_drift_schedules', ['tenant_id'], unique=False)
    if 'sb_evidence_approvals' not in existing:
        op.create_table('sb_evidence_approvals',
        sa.Column('approval_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('snapshot_hash', sa.String(length=64), nullable=False),
        sa.Column('approved_by', sa.String(length=128), nullable=False),
        sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('approval_id')
        )
        op.create_index(op.f('ix_sb_evidence_approvals_project_id'), 'sb_evidence_approvals', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_evidence_approvals_tenant_id'), 'sb_evidence_approvals', ['tenant_id'], unique=False)
    if 'sb_local_folders' not in existing:
        op.create_table('sb_local_folders',
        sa.Column('folder_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('label', sa.String(length=160), nullable=False),
        sa.Column('folder_path', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('folder_id')
        )
        op.create_index(op.f('ix_sb_local_folders_tenant_id'), 'sb_local_folders', ['tenant_id'], unique=False)
    if 'sb_projects' not in existing:
        op.create_table('sb_projects',
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=160), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('source_plugin', sa.String(length=48), nullable=False),
        sa.Column('target_plugin', sa.String(length=48), nullable=False),
        sa.Column('source_model_key', sa.String(length=255), nullable=False),
        sa.Column('source_config_json', sa.Text(), nullable=False),
        sa.Column('target_config_json', sa.Text(), nullable=False),
        sa.Column('owner_id', sa.String(length=128), nullable=False),
        sa.Column('readiness_fingerprint', sa.String(length=64), nullable=False),
        sa.Column('readiness_status', sa.String(length=32), nullable=False),
        sa.Column('readiness_checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('deployed_view_fqn', sa.String(length=255), nullable=False),
        sa.Column('active_names_json', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('project_id')
        )
        op.create_index(op.f('ix_sb_projects_owner_id'), 'sb_projects', ['owner_id'], unique=False)
        op.create_index(op.f('ix_sb_projects_source_model_key'), 'sb_projects', ['source_model_key'], unique=False)
        op.create_index(op.f('ix_sb_projects_tenant_id'), 'sb_projects', ['tenant_id'], unique=False)
    if 'sb_saved_accounts' not in existing:
        op.create_table('sb_saved_accounts',
        sa.Column('account_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=160), nullable=False),
        sa.Column('plugin_id', sa.String(length=48), nullable=False),
        sa.Column('auth_mode', sa.String(length=48), nullable=False),
        sa.Column('config_json', sa.Text(), nullable=False),
        sa.Column('encrypted_secrets', sa.Text(), nullable=False),
        sa.Column('last_test_status', sa.String(length=24), nullable=False),
        sa.Column('last_test_message', sa.Text(), nullable=False),
        sa.Column('last_tested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('account_id')
        )
        op.create_index(op.f('ix_sb_saved_accounts_plugin_id'), 'sb_saved_accounts', ['plugin_id'], unique=False)
        op.create_index(op.f('ix_sb_saved_accounts_tenant_id'), 'sb_saved_accounts', ['tenant_id'], unique=False)
    if 'sb_truth_cases' not in existing:
        op.create_table('sb_truth_cases',
        sa.Column('case_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('metric_id', sa.String(length=128), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('expected_source_value', sa.Float(), nullable=True),
        sa.Column('expected_sql', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('last_target_value', sa.Float(), nullable=True),
        sa.Column('last_passed', sa.Boolean(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('case_id')
        )
        op.create_index(op.f('ix_sb_truth_cases_project_id'), 'sb_truth_cases', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_truth_cases_tenant_id'), 'sb_truth_cases', ['tenant_id'], unique=False)
    if 'sb_verified_queries' not in existing:
        op.create_table('sb_verified_queries',
        sa.Column('query_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('sql_text', sa.Text(), nullable=False),
        sa.Column('verified_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('query_id')
        )
        op.create_index(op.f('ix_sb_verified_queries_project_id'), 'sb_verified_queries', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_verified_queries_tenant_id'), 'sb_verified_queries', ['tenant_id'], unique=False)
    if 'sb_workspace_preferences' not in existing:
        op.create_table('sb_workspace_preferences',
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('preferences_json', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('tenant_id')
        )
    if 'sb_project_members' not in existing:
        op.create_table('sb_project_members',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('user_id', sa.String(length=128), nullable=False),
        sa.Column('role', sa.String(length=24), nullable=False),
        sa.Column('granted_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['sb_projects.project_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('project_id', 'user_id', name='uq_proj_member')
        )
        op.create_index(op.f('ix_sb_project_members_project_id'), 'sb_project_members', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_project_members_tenant_id'), 'sb_project_members', ['tenant_id'], unique=False)
        op.create_index(op.f('ix_sb_project_members_user_id'), 'sb_project_members', ['user_id'], unique=False)
    if 'sb_run_jobs' not in existing:
        op.create_table('sb_run_jobs',
        sa.Column('run_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('run_kind', sa.String(length=24), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('cancel_requested', sa.Boolean(), nullable=False),
        sa.Column('worker_id', sa.String(length=96), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('summary_json', sa.Text(), nullable=False),
        sa.Column('error_message', sa.Text(), nullable=False),
        sa.Column('triggered_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['sb_projects.project_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('run_id')
        )
        op.create_index('ix_run_jobs_status_created', 'sb_run_jobs', ['status', 'created_at'], unique=False)
        op.create_index(op.f('ix_sb_run_jobs_project_id'), 'sb_run_jobs', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_run_jobs_tenant_id'), 'sb_run_jobs', ['tenant_id'], unique=False)
    if 'sb_sir_snapshots' not in existing:
        op.create_table('sb_sir_snapshots',
        sa.Column('snapshot_id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('version_tag', sa.Integer(), nullable=False),
        sa.Column('model_hash', sa.String(length=64), nullable=False),
        sa.Column('sir_json', sa.Text(), nullable=False),
        sa.Column('drop_ledger_json', sa.Text(), nullable=False),
        sa.Column('artifacts_json', sa.Text(), nullable=False),
        sa.Column('created_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['sb_projects.project_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('snapshot_id')
        )
        op.create_index(op.f('ix_sb_sir_snapshots_model_hash'), 'sb_sir_snapshots', ['model_hash'], unique=False)
        op.create_index(op.f('ix_sb_sir_snapshots_project_id'), 'sb_sir_snapshots', ['project_id'], unique=False)
        op.create_index(op.f('ix_sb_sir_snapshots_tenant_id'), 'sb_sir_snapshots', ['tenant_id'], unique=False)


def downgrade() -> None:
    op.drop_table('sb_sir_snapshots')
    op.drop_table('sb_run_jobs')
    op.drop_table('sb_project_members')
    op.drop_table('sb_workspace_preferences')
    op.drop_table('sb_verified_queries')
    op.drop_table('sb_truth_cases')
    op.drop_table('sb_saved_accounts')
    op.drop_table('sb_projects')
    op.drop_table('sb_local_folders')
    op.drop_table('sb_evidence_approvals')
    op.drop_table('sb_drift_schedules')
    op.drop_table('sb_drift_events')
    op.drop_table('sb_canonical_metrics')
    op.drop_table('sb_audit_events')
    op.drop_table('sb_ai_providers')
