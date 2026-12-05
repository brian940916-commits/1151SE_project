from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ..auth import optional_user
from ..pages import page

router = APIRouter(tags=["排課網頁"])


@router.get("/scheduling", response_class=HTMLResponse, include_in_schema=False)
def scheduling_page(request: Request, user=Depends(optional_user)):
    return page(request, "scheduling/index.html", user=user)
