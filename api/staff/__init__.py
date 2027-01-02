"""/v1/staff: the API behind the staff portal. Every endpoint needs a staff
role (see base.py) and the permission it names."""

from ninja import Router

from .accounts import router as accounts_router
from .access_requests import router as access_requests_router
from .base import staff_auth
from .overview import router as overview_router
from .consultations import router as consultations_router
from .editors import router as editors_router
from .giving import router as giving_router
from .engagement import router as engagement_router
from .groups import router as groups_router
from .guidance import router as guidance_router
from .inbox import router as inbox_router
from .live import router as live_router
from .insights import router as insights_router
from .service import router as service_router
from .support import router as support_router
from .shop import router as shop_router
from .uploads import router as uploads_router
from .messaging import router as messaging_router
from .office import router as office_router
from .payments import router as payments_router
from .people import router as people_router
from .practice_activity import router as practice_activity_router
from .profile_changes import router as profile_changes_router
from .programmes import router as programmes_router
from .publishing import router as publishing_router
from . import library  # noqa: F401  (registers music, wallpapers and the media kit on publishing)
from .production import router as production_router
from .team import router as team_router
from .testimonies import router as testimonies_router
from .video import router as video_router
from .volunteering import router as volunteering_router

router = Router(auth=staff_auth)
router.add_router("", team_router)
router.add_router("", accounts_router)
router.add_router("", people_router)
router.add_router("", publishing_router)
router.add_router("", production_router)
router.add_router("", payments_router)
router.add_router("", messaging_router)
router.add_router("", office_router)
router.add_router("", consultations_router)
router.add_router("", inbox_router)
router.add_router("", service_router)
router.add_router("", access_requests_router)
router.add_router("", profile_changes_router)
router.add_router("", programmes_router)
router.add_router("", overview_router)
router.add_router("", uploads_router)
router.add_router("", insights_router)
router.add_router("", video_router)
router.add_router("", editors_router)
router.add_router("", practice_activity_router)
router.add_router("", live_router)
router.add_router("", support_router)
router.add_router("", giving_router)
router.add_router("", shop_router)
router.add_router("", engagement_router)
router.add_router("", groups_router)
router.add_router("", guidance_router)
router.add_router("", testimonies_router)
router.add_router("", volunteering_router)
