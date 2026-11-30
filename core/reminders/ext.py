"""Extension entry (TASK-066): builds ReminderService, registers the `reminder` tool and the daily purge. Fails soft (not REQUIRED).
setup_discord runs once at wiring: it registers /remind and starts the 30 s scheduler (which waits for app.ready)."""
import logging

log = logging.getLogger(__name__)


def init(ctx) -> None:
    try:
        _init(ctx)
    except Exception as e:
        ctx.reminders = None
        log.warning("reminders.init_failed %s", type(e).__name__)


def _init(ctx) -> None:
    from core.reminders.service import ReminderService

    if ctx.tools is None or ctx.settings is None or ctx.db is None:
        return
    svc = ReminderService(ctx)
    ctx.tools.register(svc.spec)
    if ctx.jobs is not None and hasattr(ctx.jobs, "add_sweep"):
        ctx.jobs.add_sweep(svc.purge)
    ctx.reminders = svc


def setup_discord(app) -> None:
    from core.discord.reminder_commands import register_reminder_commands

    svc = app.ctx.reminders
    svc.app = app
    register_reminder_commands(app)
    svc.start()
