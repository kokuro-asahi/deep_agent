from fastapi import APIRouter, Depends, Response

from app.auth import get_current_user
from app.models import model_catalog


router = APIRouter(prefix="/v1", tags=["models"], dependencies=[Depends(get_current_user)])


@router.get("/models")
async def list_models(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return model_catalog()
