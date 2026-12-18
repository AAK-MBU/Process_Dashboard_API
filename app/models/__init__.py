"""Database models and schemas for the Process Dashboard API."""

from app.models.access import (
    AccessSource,
    Case,
    CasePrincipal,
    CasePrincipalRow,
    MockCaseCreate,
    MockCaseSystemCase,
    MockGroupMembers,
    MockSecurityGroupMember,
    ParticipantAccess,
    ParticipantCreate,
    ParticipantPublic,
    PrincipalType,
    ProcessRunParticipant,
    RunCasePublic,
    RunCaseSet,
    UserGroupCache,
    WorkflowType,
    WorkflowTypeCreate,
    normalize_az_ident,
    normalize_group_key,
    normalize_principal,
)
from app.models.api_key import (
    ApiKey,
    ApiKeyBase,
    ApiKeyCreate,
    ApiKeyPublic,
    ApiKeyWithSecret,
)
from app.models.audit_log import AuditLog, AuditLogPublic
from app.models.base import TimestampsMixin
from app.models.enums import ProcessRunStatus, StepRunStatus
from app.models.notifications import (
    GroupMailbox,
    GroupMailboxRow,
    NotificationEvent,
    NotificationOutbox,
    NotificationPublic,
    NotificationRecipients,
    NotificationRule,
    NotificationRuleIn,
    NotificationRulePublic,
    OutboxStatus,
    RecipientType,
    SpiffEvent,
)
from app.models.process import Process, ProcessBase, ProcessCreate, ProcessPublic
from app.models.process_run import (
    ProcessRun,
    ProcessRunBase,
    ProcessRunCreate,
    ProcessRunListItem,
    ProcessRunMetadataUpdate,
    ProcessRunPublic,
)
from app.models.process_step import (
    ProcessStep,
    ProcessStepBase,
    ProcessStepCreate,
    ProcessStepPublic,
)
from app.models.process_step_run import (
    ProcessStepRun,
    ProcessStepRunBase,
    ProcessStepRunCreate,
    ProcessStepRunPublic,
    ProcessStepRunUpdate,
)
from app.models.retention import (
    CleanupResult,
    CleanupStats,
    NeutralizationResult,
    RetentionUpdate,
)
from app.models.search import MatchedField

__all__ = [
    # Access (v2)
    "AccessSource",
    "Case",
    "CasePrincipal",
    "CasePrincipalRow",
    "MockCaseCreate",
    "MockCaseSystemCase",
    "MockGroupMembers",
    "MockSecurityGroupMember",
    "ParticipantAccess",
    "ParticipantCreate",
    "ParticipantPublic",
    "PrincipalType",
    "ProcessRunParticipant",
    "RunCasePublic",
    "RunCaseSet",
    "UserGroupCache",
    "WorkflowType",
    "WorkflowTypeCreate",
    "normalize_az_ident",
    "normalize_group_key",
    "normalize_principal",
    # Spiff-hændelser og notifikationer (v2)
    "GroupMailbox",
    "GroupMailboxRow",
    "NotificationEvent",
    "NotificationOutbox",
    "NotificationPublic",
    "NotificationRecipients",
    "NotificationRule",
    "NotificationRuleIn",
    "NotificationRulePublic",
    "OutboxStatus",
    "RecipientType",
    "SpiffEvent",
    # Audit Log
    "AuditLog",
    "AuditLogPublic",
    # Enums
    "StepRunStatus",
    "ProcessRunStatus",
    # Mixins
    "TimestampsMixin",
    # Process
    "Process",
    "ProcessBase",
    "ProcessCreate",
    "ProcessPublic",
    # Process Step
    "ProcessStep",
    "ProcessStepBase",
    "ProcessStepCreate",
    "ProcessStepPublic",
    # Process Run
    "ProcessRun",
    "ProcessRunBase",
    "ProcessRunCreate",
    "ProcessRunMetadataUpdate",
    "ProcessRunListItem",
    "ProcessRunPublic",
    # Process Step Run
    "ProcessStepRun",
    "ProcessStepRunBase",
    "ProcessStepRunCreate",
    "ProcessStepRunUpdate",
    "ProcessStepRunPublic",
    # API Key
    "ApiKey",
    "ApiKeyBase",
    "ApiKeyCreate",
    "ApiKeyPublic",
    "ApiKeyWithSecret",
    # Retention
    "NeutralizationResult",
    "RetentionUpdate",
    "CleanupResult",
    "CleanupStats",
    # Search
    "MatchedField",
]

# Rebuild models to resolve forward references
# This is necessary when models are split across multiple files
Process.model_rebuild()
ProcessStep.model_rebuild()
ProcessRun.model_rebuild()
ProcessStepRun.model_rebuild()
ProcessPublic.model_rebuild()
ProcessStepPublic.model_rebuild()
ProcessRunPublic.model_rebuild()
ProcessStepRunPublic.model_rebuild()
AuditLog.model_rebuild()
