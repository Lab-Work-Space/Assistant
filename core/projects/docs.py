"""Drive documents of a project (spec 4.7, 9.7). Any failure gives None; the caller has its own fallback (a file)."""
import asyncio
import base64
import hashlib

from core.library.service import _ID, _LINK
from core.mcp.gateway import PROJECT_DOC_MAX
from core.projects.gdoc_docx import to_docx


class Docs:
    def __init__(self, px):
        self.px = px

    async def save(self, project: dict, name: str, md: str) -> str | None:
        ctx, pid = self.px.ctx, project["id"]
        try:
            root = await ctx.settings.get("library.drive_founder")
            gw, persona = ctx.mcp, ctx.personas.get("praw")
            if gw is None or persona is None or root == "none":
                return self._fail(pid, "not_configured")
            folder = project.get("drive_folder_id")
            if folder is None or project.get("drive_root") != root:
                ok, text, err = await gw.drive_project(persona, "create_drive_folder", {
                    "folder_name": f"P-{pid} {project['topic']}"[:120], "parent_folder_id": root}, pid)
                m = _ID.findall(text) if ok else []
                if not m:
                    return self._fail(pid, err or "parse_failed")
                folder = m[-1]
                await ctx.db.execute("UPDATE projects SET drive_root=?2, drive_folder_id=?3 WHERE id=?1", pid, root, folder)
            name = name.replace("/", "-").replace("\\", "-")
            name, data = name.removesuffix(".md")[:115], await asyncio.to_thread(to_docx, md)  # long text: not on the event loop
            err = "service_error"
            if len(data) <= PROJECT_DOC_MAX:
                ok, text, err = await gw.drive_project(persona, "import_to_google_doc", {
                    "file_name": f"{name}.docx", "source_format": "docx",  # the server cuts the last suffix
                    "base64_content": base64.b64encode(data).decode(), "base64_sha256": hashlib.sha256(data).hexdigest(),
                    "folder_id": folder}, pid)
            if err == "service_error":  # too large, or refused: plain Markdown, without the font. Never after a timeout: the document may exist
                ok, text, err = await gw.drive_project(persona, "import_to_google_doc", {
                    "file_name": f"{name}.md", "source_format": "md", "content": md, "folder_id": folder}, pid)
            link = _LINK.findall(text) if ok else []
            return link[-1] if link and 24 <= len(link[-1]) <= 400 else self._fail(pid, err or "no_link")
        except Exception as e:
            return self._fail(pid, type(e).__name__)

    def _fail(self, pid, why) -> None:
        self.px.log("project.doc_failed", "WARNING", project=pid, error=why)
