# Department staff and specialist QA — design (TASK-098)

Owner request 2026-12-26 (translated): every department head can ask HR to create and prepare staff for the department, so that a head has members who are each strong in one field and does not carry the work alone; and QA members, each strong in a different field, check the work in the greatest detail. Owner decision 2026-12-26: **option B, fully automatic**. HR creates the member without a click and the Founder is told afterwards. The owner accepted the design as it was offered in chat, and after the builder check chose **staffing and dividing work at planning time only** (not in the middle of a project).

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions (S-1 asking, S-2 HR writes the profile, S-3 host checks and limits, S-4 the notice, S-5 sharing work, S-6 QA lenses, S-7 cost, S-8 idle staff, S-9 switches) · Constraints · Left to the sa spec · Builder check

## Facts (2026-12-26, master 8d2d93b)
- `/hire`, `/fire`, `/move` exist (`core/growth/personas.py`), for approver humans in the settings channel. No model can call them. No hired persona exists on the VPS.
- A hired persona works at once, without a restart. Without its own Discord token it speaks through Praw with its name in front.
- A hired persona is a fixed template (`prompts/_system/hired-persona.md`) plus a role line of at most 300 characters. It has no place for expertise or working method.
- Only the `dev` department has members. The other heads work alone.
- A project task has one maker and one checker. The check is one run whose only tool is `project_step`: it cannot search or open a source. The second return makes the task `stuck`, so there is one rework.
- At most 3 project runs (rounds, checks, reports, closings) run at the same time.
- A persona's tool list does not limit the built-in tools; only its `deny` list does (`core/agent_tools/registry.py`). Every enabled persona is listed in every system prompt.
- TASK-087 made it an anti-goal that an agent can change any persona setting. Option B lifts this for one path only: HR creating a department member. Changing, moving, firing or re-tooling a persona stays with humans.
- TASK-096 is the precedent for an automatic start from a run that read web pages: one short checked line leaves the round, and caps and host checks limit the rest.

## Intent
Real project work should come out deeper and with fewer mistakes: specialists make it, the head answers for it, and several reviewers with different eyes try to find what is wrong before the owner sees it.

## Goals
- A head who lacks a skill gets a prepared specialist in minutes, with no human step.
- Each specialist has real working instructions for its field, not only a title.
- The plan divides a department's work among its members, who work at the same time, and the head hands in one combined result.
- Every project result is checked from each angle that matters for it, by reviewers who can look things up.
- The owner always sees who was created, why, with which text, and can remove them with one press.

## Non-goals
- A Discord bot account for each member.
- New company access for members. They have no company-tool writes.
- Members for the `praw` and HQ departments, or new departments.
- Changing or firing existing personas by a model.
- Asking for staff, or dividing a task, while a project is running (owner 2026-12-26). `/project revise` makes a new plan and may staff again.
- Checks of code by running it. Code tasks keep their own pull-request flow.

## Anti-goals (failure even if it works)
- Text hidden in a web page decides what a permanent member is told to do.
- Staff that grows without limit, or members who do the same thing.
- A member gets a tool its head does not have.
- QA that always says yes, or that sends work back for style until the task is stuck.
- A budget card that hides the cost of the extra checks.

## Approaches
- **A. HR prepares, the Founder presses one card per person.** Safest; offered and recommended. Not chosen.
- **B. HR creates the member by itself and the Founder is told — chosen by the owner 2026-12-26.** Fast, and projects never wait. Risk accepted by the owner: a run that was steered by a web page may ask for a wrong member. S-3 and S-4 limit what such a member can be and do.
- **C. Temporary helpers for one task only.** No permanent members, so less risk, but nothing learned is kept and the owner asked for staff. Rejected.
- For QA: **several fixed reviewers, chosen by the host** over "one stronger checker" (one view misses whole classes of mistakes) and over "QA created by HR" (the guard must not be written by the path it guards).

## Decisions

### S-1. Asking for a member
- A member is always for one department and has one asking head: the persona that `settings.head()` names for it.
- **After a brainstorm, before the plan:** a new staffing step. Each head that took part in the meeting is asked once which skill its department lacks for this work, and may answer "none". The host waits for the new members, at most 10 minutes in all, and then the report run starts with the current staff list. The step delays only the report; no work is running yet. A failure or a timeout means the plan is made with the staff there is.
- **In chat:** a person asks a head for its own department, or asks Fahsai or Praw and names the department. The host records that department's head as the asker.
- The request has three short fields: the missing skill, why, and what the member will do first.
- A member can never ask for a member.

### S-2. HR writes the profile
- A separate run of Fahsai writes the profile. It sees only the three request fields (marked as untrusted), the list of current staff, and the writing rules. It has no web, files, knowledge or chat, and one tool to hand in the profile.
- First it decides whether somebody already covers the skill. If so, it names that persona and nobody is created.
- The profile has: name, short role, field of expertise, how it works step by step, what good work in this field looks like, typical mistakes to look for, and what it must not do or must hand back to the head.
- The profile says how to work. It never contains facts about the company, figures or customer data.

### S-3. What the host checks and limits
- Code, not a model, enforces: a real department and its head; the skill is not already covered by name; lengths; no secret, link, mention or personal data; no text about permissions, approvals, spending limits, other personas' rules or ignoring instructions. The check must let ordinary legal, finance and sales specialists through (words such as contract, law and price are allowed); the lesson rule `hq_reason` is therefore not reused. A refused profile gets two more tries, then the request ends.
- The host makes the id and the aliases. The profile is at most 3000 characters, tested with Thai.
- The profile is placed under the fixed template, and the template says that it wins.
- **Tools:** a fixed list for members, cut down to what the head has: reading, search, calculation, knowledge of the own department, and `task_update`. Everything else is put on the member's `deny` list, because the tool list alone does not limit built-in tools. Never tools that start work, hire, approve, build or write to a company system.
- **Model:** one fixed model for all members, the middle one. Profiles are also written with that model, through a field that only the host sets.
- **Caps:** 3 members per department created this way, 12 in the company, 3 a day. Removing a member frees its place, but not the day's count. The current `dev` members do not count.
- A member that was fired cannot be created again under the same name (exists today).

### S-4. Telling the owner
- Each new member is posted in the approvals channel with the full profile (as a file when long), who asked, why, and whether the request came after a run that had read web pages. The host checks before the hire that it can post there. A post that fails is sent again until it arrives.
- The post has one button, **Remove** (Founder only, a second press to confirm). Unfinished project tasks of that member go to the head, not to Praw; other open tasks too.
- Every creation, refusal and removal is in the audit log, marked as made by HR and not by a human. The full profile is kept with the member, outside the project tables, so deleting a project never deletes it. Application logs carry ids and codes only.

### S-5. Sharing the work
- The planner gets the staff list with each member's field and is told to give work to the specialist, and to the head only what has no specialist.
- When two or more members of one department work on the same thing, the plan has a task of the head that waits for them and combines their results. The head answers for that result.
- This uses the plan as it is today (`maker`, `needs`): members run at the same time within the limit of 3, and the owner sees every task, maker and cost on the card before approving.
- When a member cannot do its task (disabled or removed), its head takes over. Praw is the last resort.
- Outside projects a head keeps using `task_create` for its members.

### S-6. QA lenses
- Four reviewers, each with a written checklist kept in the repository and reviewed by humans:
  1. **Facts and sources:** each claim has a source, the source says it, and it is current.
  2. **Figures and money:** sums, units, VAT, assumptions, the same number everywhere.
  3. **Security, privacy and law:** personal data, contracts, licences, promises the company cannot keep.
  4. **User's view:** can the real reader use it, is anything missing, is it clear in Thai.
- They are checklist files with a display name, not personas: they do not join the staff list of every prompt, and nobody can hire, change or remove them from Discord.
- The existing check (is every part of "Done when" met) stays and runs first. When it accepts, the chosen lenses run, at the same time when there are free places.
- **The host chooses the lenses.** Facts and the user's view always run. Figures runs when the task or the result has amounts or calculations. Security and law runs when it touches personal data, contracts, access or customers. When unsure, the lens runs.
- A reviewer can search, calculate, and open addresses that its own searches return. Opening the addresses written in the result is wanted, so that a source can really be checked; Gate 1 decides under which rule, because the maker's model wrote them. A reviewer cannot write.
- Each reviewer returns findings, each with the place, what is wrong, and how it was checked, marked **must fix** or **suggestion**. Only a must-fix finding sends the work back. Style alone is never one.
- All must-fix findings of one pass go back together as one return. **Lens returns are counted apart from the returns of the first check**, at most 2, so a task gets a real rework after each.
- In the next pass Facts runs again, and every lens that objected; they check their own findings first.
- The task is `done` when every chosen lens accepts. A lens that cannot run is tried again; if it still cannot, the task waits for the owner with the note "not checked" and the buttons **Try again** and **Accept unchecked**. It is never counted as accepted in silence.
- After the last return the task is `stuck` as today, and the card shows what is still open.

### S-7. Cost
- The report shows the checks as their own line, as a **range**: from the lenses that always run to all four, because some lenses are chosen only when the result exists. Without enough past data it says so.
- Staffing after a meeting, profiles made there, and lens runs count in that project's budget. A request from chat counts as ordinary use.

### S-8. Members without work
- A member without any run for 30 days is listed once a month in one post to the owner, with the **Remove** button. Nothing is removed by itself.

### S-9. Switches
- `staff.auto_hire` and `qa.lenses`, both seeded **off** and turned on by a Founder after the live test. Off means: heads cannot ask, and projects use the one check of today. Existing members keep working.

## Constraints
- One bot process, 1 CPU, 3.9 GB. New work is engine runs that wait on the network; no new worker and no new dependency.
- The staff list is part of every system prompt, so each member adds cost to every run. Members' lines stay short, and the caps in S-3 bound it.
- The repository is public: profiles of created members live only in the database.
- A database change needs a migration, so the first release is a manual install.

## Left to the sa spec
- Tables for profiles, requests, the staffing step, lens results and findings; where a hire made by HR is marked (`personas_runtime.updated_by` refuses `agent:` values today); retention; the migration.
- Several lens runs for one task: the states between accept and done, what a restart does in each, the in-flight keys and lost-run handling in `core/projects/rounds.py`, `runner.py` and `repo.py`, which assume one run per task.
- Tool names and schemas, error codes, exact card and message texts (Thai and English).
- The exact rule by which the host chooses the lenses, with Thai and English examples.
- The trust state of each new run, and the full list of writers of each trusted field.
- Each new automatic start on cancel, restart, cost gate and orphan (rule of 2026-12-26).
- How lenses share the 3 places so that two projects cannot block each other.
- Length limits with Thai text at the limit.

## Builder check (2026-12-26)
A fresh reader compared the first version with the code. The facts held. Settled as main-thread calls: who asks at report time and in chat (S-1), the text check and the `deny` list (S-3), a notice that cannot be posted (S-4), who takes over a removed member's task (S-5), a separate count for lens returns and what "not checked" does (S-6), the cost range (S-7). Settled by the owner: no hiring or dividing in the middle of a project, because one task has one maker in the runner, and parts made later would not be in the plan the owner approved.
