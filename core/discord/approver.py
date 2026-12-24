"""Discord ApproverPolicy (spec 10.7.3), the 'appr' button handler (10.7.4) and the actor helper for G2-07."""
import discord

from core.discord import strings
from core.discord.buttons import CUSTOM_ID  # noqa: F401  (re-exported for 018B)
from core.discord.embeds import split_action
from core.interfaces import Actor


class DiscordRoleApproverPolicy:
    """Fresh fetch_member on every call; cached roles are never used (G1-14.4). Any failure is False."""
    surface = "discord"

    def __init__(self, guild_fn, role_id_fn, log, founder_name: str = ""):
        self._guild, self._role, self.log, self._founder = guild_fn, role_id_fn, log, founder_name

    async def is_approver(self, actor: Actor) -> bool:
        if actor.kind != "discord":
            return False
        try:
            role_id, guild = self._role(), self._guild()
            if role_id is None or guild is None:
                return False
            member = await guild.fetch_member(int(actor.user_id))
            return any(r.id == role_id for r in member.roles)
        except Exception as e:  # NotFound, HTTPException, anything: fail closed
            self.log.write_log("approvals", "approval.policy_error", "WARNING", error=type(e).__name__)
            return False

    def founder_role_id(self) -> int | None:
        """TASK-081: the Founder role id, resolved on every call. Must be unique, unmanaged, not @everyone and hold Administrator."""
        g = self._guild()
        if g is None or not self._founder:
            return None
        hits = [r for r in g.roles if r.name == self._founder]
        if len(hits) == 1 and not hits[0].managed and hits[0].id != g.id and hits[0].permissions.administrator:
            return hits[0].id
        self.log.write_log("approvals", "owner.founder_role_unresolved", "WARNING", matches=len(hits))
        return None

    async def is_founder(self, actor: Actor) -> bool:
        if actor.kind != "discord":
            return False
        try:
            rid = self.founder_role_id()
            if rid is None:
                return False
            member = await self._guild().fetch_member(int(actor.user_id))
            return not member.bot and any(r.id == rid for r in member.roles)
        except Exception as e:  # fail closed
            self.log.write_log("approvals", "approval.policy_error", "WARNING", error=type(e).__name__)
            return False


def actor_from_interaction(app, interaction) -> Actor | None:
    """The only place a surface=discord Actor is built from an event (G2-07): a real component/command interaction from
    a non-bot guild user in the configured guild and an allowlisted channel. None means refuse."""
    if getattr(interaction, "type", None) not in (discord.InteractionType.component, discord.InteractionType.application_command,
                                                       discord.InteractionType.modal_submit):
        return None
    user = getattr(interaction, "user", None)
    uid = getattr(user, "id", None)
    if not isinstance(uid, int) or getattr(user, "bot", False) or getattr(interaction, "guild_id", None) != app.cfg.discord_guild_id:
        return None
    cid = getattr(interaction, "channel_id", None)
    ch = getattr(interaction, "channel", None) or app.intake.get_channel(cid)
    if ch is None or not app.gate.channel_ok(ch):
        return None
    return Actor("discord", str(uid), str(getattr(user, "display_name", "") or ""))


_OUTCOME = {"approved": strings.APPROVED, "rejected": strings.REJECTED, "not_approver": strings.NOT_APPROVER,
            "expired": strings.EXPIRED, "already_decided": strings.ALREADY_DECIDED, "not_found": strings.BUTTON_INACTIVE,
            "stale": "Card changed; re-read and click again. / การ์ดเปลี่ยนแล้ว โปรดอ่านใหม่แล้วกดอีกครั้ง"}


def make_approval_button_handler(app):
    async def handler(interaction, action: str, approval_id: str) -> None:
        actor = actor_from_interaction(app, interaction)
        action, rev = split_action(action)  # artifact cards carry the grant rev in the action (G050-03)
        out = "not_approver" if actor is None else (await app.ctx.approvals.decide(approval_id, action, actor, rev)).outcome
        await interaction.followup.send(_OUTCOME.get(out, strings.INTERNAL_ERROR), ephemeral=True)
    return handler
