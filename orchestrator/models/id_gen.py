from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def next_job_id(db: AsyncSession) -> str:
    result = await db.execute(text("SELECT nextval('video_job_seq')"))
    seq = result.scalar_one()
    return f"J-{seq:04d}"
