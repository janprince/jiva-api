"""/v1/staff: the API behind the staff portal. Every endpoint needs a staff
role (see base.py) and the permission it names."""

from ninja import Router

from .base import staff_auth
from .payments import router as payments_router
from .people import router as people_router
from .publishing import router as publishing_router
from .team import router as team_router

router = Router(auth=staff_auth)
router.add_router("", team_router)
router.add_router("", people_router)
router.add_router("", publishing_router)
router.add_router("", payments_router)
