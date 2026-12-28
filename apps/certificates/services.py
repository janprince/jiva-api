"""Issuing, revoking and checking certificates. See models.py."""

import re

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.people.models import Person

from .models import Certificate, CertificateCounter, CertificateKind
from .pdf import verify_url

CODE_RE = re.compile(r"JCF-C-(\d{4})-(\d{4,})", re.IGNORECASE)
LEVEL_CONTEXT = "Inner Space Programme"


class CertificateRefused(Exception):
    pass


def format_code(year: int, number: int) -> str:
    return f"JCF-C-{year}-{number:04d}"


def find_code(text: str) -> str | None:
    """JCF-C-YYYY-NNNN anywhere in `text` (a bare code or a link), tidied."""
    match = CODE_RE.search(text or "")
    return format_code(int(match.group(1)), int(match.group(2))) if match else None


def _next(year: int) -> int:
    CertificateCounter.objects.get_or_create(year=year)
    CertificateCounter.objects.filter(year=year).update(last=F("last") + 1)
    return CertificateCounter.objects.get(year=year).last


def _issue(person: Person, *, kind: str, title: str, context_title: str = "", course=None, level: str = "",
           staff=None) -> Certificate | None:
    """Issue once; None when the course or level already has one."""
    lookup = {"course": course} if kind == CertificateKind.COURSE else {"level": level}
    if Certificate.objects.filter(person=person, kind=kind, **lookup).exists():
        return None
    now = timezone.now()
    try:
        with transaction.atomic():
            number = _next(now.year)
            return Certificate.objects.create(
                code=format_code(now.year, number), year=now.year, number=number, person=person, kind=kind,
                course=course, level=level, title=title, context_title=context_title, holder_name=person.name,
                issued_at=now, issued_by=staff)
    except IntegrityError:  # issued at the same moment elsewhere
        return None


def issue_level(person: Person, level: str, *, staff) -> Certificate:
    from apps.memberships.models import Level

    if level not in Level.values:
        raise CertificateRefused("Choose a level: " + ", ".join(Level.values) + ".")
    cert = _issue(person, kind=CertificateKind.LEVEL, level=level,
                  title=f"Level {Level.rank(level)} · {Level(level).label}", context_title=LEVEL_CONTEXT, staff=staff)
    if cert is None:
        raise CertificateRefused("They already have a certificate for this level.")
    return cert


def issue_course(person: Person, course, *, staff=None) -> Certificate:
    cert = _issue(person, kind=CertificateKind.COURSE, course=course, title=course.title, staff=staff)
    if cert is None:
        raise CertificateRefused("They already have a certificate for this course.")
    return cert


def finished_courses(person: Person):
    """Published courses with at least one published lesson, all finished."""
    from apps.learning.models import Course

    account = getattr(person, "account", None)
    if account is None:
        return Course.objects.none()
    published = Q(lessons__status="PUBLISHED")
    done = Q(lessons__status="PUBLISHED", lessons__progress__account=account,
             lessons__progress__completed_at__isnull=False)
    return (Course.objects.filter(status="PUBLISHED")
            .annotate(total=Count("lessons", filter=published, distinct=True),
                      done=Count("lessons", filter=done, distinct=True))
            .filter(total__gt=0, done=F("total")))


def sync(person: Person) -> None:
    """Issue any course certificate still owed."""
    have = set(Certificate.objects.filter(person=person, kind=CertificateKind.COURSE)
               .values_list("course_id", flat=True))
    for course in finished_courses(person).exclude(id__in=have):
        _issue(person, kind=CertificateKind.COURSE, course=course, title=course.title)


def next_level(person: Person) -> dict | None:
    """The Inner Space level they are on, while it has no certificate yet."""
    from apps.memberships import services as memberships
    from apps.memberships.models import Level, Program
    from apps.people.card import student_summary

    membership = memberships.current_membership(person, Program.INNER_SPACE)
    if membership is None or not membership.level:
        return None
    if Certificate.objects.filter(person=person, kind=CertificateKind.LEVEL, level=membership.level).exists():
        return None
    summary = student_summary(person) or {}
    total = summary.get("lessons_total") or 0
    return {"level": membership.level, "number": Level.rank(membership.level), "title": Level(membership.level).label,
            "percent": round(100 * (summary.get("lessons_done") or 0) / total) if total else 0}


@transaction.atomic
def revoke(cert: Certificate, reason: str) -> Certificate:
    cert = Certificate.objects.select_for_update().get(pk=cert.pk)
    if cert.is_revoked:
        raise CertificateRefused("It is already revoked.")
    cert.revoked_at, cert.revoked_reason = timezone.now(), (reason or "").strip()[:255]
    cert.save(update_fields=["revoked_at", "revoked_reason", "updated_at"])
    return cert


@transaction.atomic
def restore(cert: Certificate) -> Certificate:
    cert = Certificate.objects.select_for_update().get(pk=cert.pk)
    cert.revoked_at, cert.revoked_reason = None, ""
    cert.save(update_fields=["revoked_at", "revoked_reason", "updated_at"])
    return cert


def as_json(cert: Certificate) -> dict:
    return {
        "code": cert.code, "kind": cert.kind, "title": cert.title, "context_title": cert.context_title,
        "holder_name": cert.holder_name, "level": cert.level or None,
        "course_slug": cert.course.slug if cert.course_id else None, "issued_at": cert.issued_at,
        "status": "REVOKED" if cert.is_revoked else "VALID", "revoked_at": cert.revoked_at,
        "verify_url": verify_url(cert.code),
    }


def public_json(cert: Certificate) -> dict:
    """What anyone may see (D-169): name, title, date and whether it is valid."""
    return {"code": cert.code, "status": "REVOKED" if cert.is_revoked else "VALID", "holder_name": cert.holder_name,
            "title": cert.title, "context_title": cert.context_title, "issued_at": cert.issued_at}
