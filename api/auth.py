"""Sign-in that allauth does not cover: one-time sign-in links (emailed after
a guest pays). Everything else is allauth's, at /_allauth/."""

from ninja import Router, Schema
from ninja.errors import HttpError

from apps.identity import links
from apps.identity.tokens import issue_tokens

from .payments import TokensOut

router = Router(tags=["auth"])


class LinkIn(Schema):
    token: str


@router.post("/sign-in-link", response=TokensOut, auth=None, summary="Sign in with a one-time link")
def sign_in_with_link(request, body: LinkIn):
    """The website page the emailed link opens POSTs its token here (never on
    a GET, so mail scanners that open links cannot spend it). Works once,
    within 30 minutes; otherwise 410."""
    try:
        account = links.use(body.token)
    except links.LinkGone:
        raise HttpError(410, "This link has expired or was already used. Sign in with your email instead.") from None
    return issue_tokens(request, account)
