from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

ROOT = Path(__file__).resolve().parents[3]
templates = Jinja2Templates(directory=str(ROOT / 'templates'))
router = APIRouter(tags=['排課網頁'])


@router.get('/scheduling', response_class=HTMLResponse, include_in_schema=False)
def scheduling_page(request: Request):
    # Token is deliberately supplied by the user in the page and kept in JS memory.
    return templates.TemplateResponse(request=request, name='scheduling/index.html', context={'user': None})
