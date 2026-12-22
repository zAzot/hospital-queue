from fastapi import APIRouter, Depends

from ..deps import authorize
from ..models import Account
from ..schemas import UserResponse


def add_profile_routes(router: APIRouter) -> None:
    """Однакові для всіх ролей маршрути `/home` і `/me` (раніше копіювались у кожному роутері)."""

    @router.get("/home")
    async def home():
        return {"message": "stub"}

    @router.get("/me", response_model=UserResponse)
    async def me(account: Account = Depends(authorize)):
        return account
