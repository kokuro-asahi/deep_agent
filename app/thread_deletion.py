from asyncio import to_thread

from app.business_store import business_store
from app.errors import raise_thread_not_found


async def delete_thread(user_id: str, thread_id: str) -> None:
    if not await to_thread(business_store.delete_thread, user_id, thread_id):
        raise_thread_not_found()
