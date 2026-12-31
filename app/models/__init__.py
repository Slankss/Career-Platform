"""Tüm modeller. `from app.models import Company` biçiminde içe aktarılır."""

from __future__ import annotations

from app.models.application import Application, ApplicationEvent, ApplicationSnapshot, Interview
from app.models.company import Company, CompanyNote, Contact, Tag, company_tags
from app.models.cover_letter import CoverLetter
from app.models.cv import AtsReport, Resume, ResumeUpload, ResumeVersion
from app.models.interview import Question, QuestionSet, StarStory
from app.models.job import (
    AtsBoard,
    JobPosting,
    JobSourceState,
    PageWatch,
    PageWatchItem,
    SavedJob,
    SavedSearch,
    SkillTrendSnapshot,
)
from app.models.outreach import (
    Attachment,
    Campaign,
    MailAccount,
    MailTemplate,
    OutreachMessage,
    Suppression,
    template_attachments,
)
from app.models.reminder import Reminder
from app.models.system import LLMCall, Notification, TaskRun
from app.models.user import AuditLog, Credential, Invite, LoginAttempt, Preference, SystemSetting, User

__all__ = [
    "Application",
    "ApplicationEvent",
    "ApplicationSnapshot",
    "AtsBoard",
    "AtsReport",
    "Attachment",
    "AuditLog",
    "Campaign",
    "Company",
    "CompanyNote",
    "Contact",
    "CoverLetter",
    "Credential",
    "Interview",
    "Invite",
    "JobPosting",
    "JobSourceState",
    "LLMCall",
    "LoginAttempt",
    "MailAccount",
    "MailTemplate",
    "Notification",
    "OutreachMessage",
    "PageWatch",
    "PageWatchItem",
    "Preference",
    "Question",
    "QuestionSet",
    "Reminder",
    "Resume",
    "ResumeUpload",
    "ResumeVersion",
    "SavedJob",
    "SavedSearch",
    "SkillTrendSnapshot",
    "StarStory",
    "Suppression",
    "SystemSetting",
    "Tag",
    "TaskRun",
    "User",
    "company_tags",
    "template_attachments",
]
