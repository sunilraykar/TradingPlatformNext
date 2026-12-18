"""Independent FUTURES Swing OI monitoring worker."""
import asyncio
from app.services.swing_oi_monitor import run_mode


async def run_scheduler() -> None:
    await run_mode("FUTURES")
