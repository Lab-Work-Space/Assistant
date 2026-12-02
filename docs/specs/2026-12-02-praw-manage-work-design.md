# Praw creates, edits and cancels work — design (TASK-076)

Owner request 2026-12-02: Praw can create, edit and cancel work of every kind: bot tasks (/task), reminders and ClickUp tasks.

## Contents
- Intent · Facts · Decisions · Constraints · Non-goals · Left to the sa spec

## Intent
A human asks Praw in chat ("cancel FIN-0042", "move my reminder to 5 pm", "close that ClickUp task") and Praw does it, instead of the human typing slash commands.

## Facts (code, 2026-12-02)
- Bot tasks: `task_create` exists (core/agent_tools/task.py). Edit and cancel exist only for humans: `/task edit`, `/task cancel` and the Cancel button (core/discord/commands.py `_lookup` + `_task_creator`; allowed = the task's human creator, or an approver via `approver_policy.is_approver`). Service methods `TaskService.edit(t, field, raw, actor_ref)` and `TaskService.cancel(t, actor_ref, reason)` already exist, with audit_log rows.
- When Praw creates a task for a human, `created_by_kind='human'`, `created_by_id=<that human>` (service.py:44).
- Reminders: the `reminder` tool (core/reminders/service.py) has actions create, list, cancel (own reminders only); no edit.
- ClickUp: the MCP has `createTask` and `updateTask` (write class, scoped); Praw is allowed by id (mcp/access.toml). No delete tool (owner decision OQ-4).

## Decisions (owner, 2026-12-02)
- D1 New agent tools `task_edit(code, field, value)` and `task_cancel(code, reason?)` that call the existing service methods. Same permission rule as the slash commands: the human who triggered the run is the task's human creator, or is an approver. Fail closed when the approver check errors.
- D2 Guards: only in a run triggered by a human message (no autonomous, scheduled, brainstorm or task-thread runs); refused in a tainted run (after any read of untrusted content), like `task_create`; audit_log actor records the human and that Praw acted (e.g. `praw for <user>`).
- D3 Reminder tool gets an `edit` action (time and/or text) on the human's own active reminder, with the same validation as create.
- D4 ClickUp cancel = `updateTask` to a closed/cancelled status of that list; never delete. Prompt guidance only, no code.
- D5 Praw's prompt and the delegation fragment teach the new actions and to report the real result code; never claim success without the tool's ok.

## Constraints
- Reuse TaskService.edit/cancel and the commands' permission helpers (move the creator/approver check into a shared place rather than copy it).
- Existing behaviour of slash commands unchanged.

## Non-goals
- Deleting ClickUp tasks; editing other people's reminders; bulk operations.

## Left to the sa spec
- Exact tool schemas, error tokens, whether other personas (heads) also get task_edit/task_cancel or Praw only, where the shared permission check lives, audit actor format, prompt text.
