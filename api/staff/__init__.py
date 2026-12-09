"""/v1/staff: the API behind the staff portal. Every endpoint needs a staff
role (see base.py) and the permission it names."""

from ninja import Router

from .accounts import router as accounts_router
from .base import staff_auth
from .messaging import router as messaging_router
from .payments import router as payments_router
from .people import router as people_router
from .publishing import router as publishing_router
from .team import router as team_router

router = Router(auth=staff_auth)
router.add_router("", team_router)
router.add_router("", accounts_router)
router.add_router("", people_router)
router.add_router("", publishing_router)
router.add_router("", payments_router)
router.add_router("", messaging_router)
