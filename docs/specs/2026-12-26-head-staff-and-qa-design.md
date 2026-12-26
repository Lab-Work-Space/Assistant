# Department staff and specialist QA — design (TASK-098)

Owner request 2026-12-26 (translated): every department head can ask HR to create and prepare staff for the department, so that a head has members who are each strong in one field and does not carry the work alone; and QA members, each strong in a different field, check the work in the greatest detail. Owner decision 2026-12-26: **option B, fully automatic**. HR creates the member without a click and the Founder is told afterwards. The owner accepted the design below as it was offered in chat.

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions (S-1 asking, S-2 HR writes the profile, S-3 host checks and limits, S-4 the notice, S-5 sharing work, S-6 QA lenses, S-7 cost, S-8 idle staff, S-9 switches) · Constraints · Left to the sa spec

## Facts (2026-12-26, master 8d2d93b)
- `/hire`, `/fire`, `/move` exist (`core/growth/personas.py`), for approver humans in the settings channel. No model can call them. No hired persona exists on the VPS.
- A hired persona works at once, without a restart. Without its own Discord token it speaks through Praw with its name in front.
- A hired persona is a fixed template (`prompts/_system/hired-persona.md`) plus a role line of at most 300 characters. It has no place for expertise or working method.
- Only the `dev` department has members. The other heads work alone.
- A project task has one maker and one checker. The check is one run whose only tool is `project_step`: it cannot search or open a source. Two returns make the task `stuck`.
- At most 3 project rounds run at the same time. Every enabled persona is listed in every system prompt.
- TASK-087 made it an anti-goal that an agent can change any persona setting. Option B lifts this for one path only: HR creating a department member. Changing, moving, firing or re-tooling a persona stays with humans.
- TASK-096 is the precedent for an automatic start from a run that read web pages: one short checked line leaves the round, and caps and host checks limit the rest.

## Intent
Real project work should come out deeper and with fewer mistakes: specialists make it, the head answers for it, and several reviewers with different eyes try to find what is wrong before the owner sees it.

## Goals
- A head who lacks a skill gets a prepared specialist in minutes, with no human step.
- Each specialist has real working instructions for its field, not only a title.
- A head can divide its own task among its members and hand in one combined result.
- Every project result is checked from each angle that matters for it, by reviewers who can look things up.
- The owner always sees who was created, why, with which text, and can remove them with one press.

## Non-goals
- A Discord bot account for each member.
- New company access for members. They have no company-tool writes.
- Members for the `praw` and HQ departments, or new departments.
- Changing or firing existing personas by a model.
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
- Only a department head can ask, and only for its own department. The host sets the department; the head never names it.
- The request has three short fields: the skill that is missing, why, and what the member will do first.
- Three ways: a person tells the head or Fahsai (HR) in chat; the head asks by itself in a project round; the meeting owner lists missing skills while it writes a project report, before the plan is made.
- Asking never stops the work. In a round the task goes on with the head and the new member can join from the next round.
- A member can never ask for a member.

### S-2. HR writes the profile
- A separate run of Fahsai writes the profile. It sees only the three request fields (marked as untrusted), the list of current staff, and the writing rules. It has no web, files, knowledge or chat, and one tool to hand in the profile.
- First it decides whether somebody already covers the skill. If so, it names that persona and nobody is created.
- The profile has: name, short role, field of expertise, how it works step by step, what good work in this field looks like, typical mistakes to look for, and what it must not do or must hand back to the head.
- The profile says how to work. It never contains facts about the company, figures or customer data.

### S-3. What the host checks and limits
- Code, not a model, enforces: the asker is the head of that department; the skill is not already covered by name; lengths; no secret, link, mention or personal data; no text about permissions, approvals, money limits, other personas' rules or ignoring instructions. A refused profile gets two more tries, then the request ends and the head goes on alone.
- The profile is placed under the fixed template, and the template says that it wins.
- **Tools** come from a fixed list for members, cut down to what the head has: reading, search, calculation, knowledge of the own department, and `task_update`. Never tools that start work, hire, approve, build or write to a company system.
- **Model:** the host picks from the existing persona models; the default is the middle one, not the most expensive.
- **Caps:** 3 members per department created this way, 12 in the company, 3 a day. The five current `dev` members do not count.
- A member that was fired cannot be created again under the same name.

### S-4. Telling the owner
- Each new member is posted at once in the approvals channel with the full profile (as a file when long), who asked, why, and whether the request came from a run that had read web pages.
- The post has one button, **Remove** (Founder only, a second press to confirm). It does what `/fire` does. Open tasks of that member go back to the head.
- Every creation, refusal and removal is in the audit log. Application logs carry ids and codes only.

### S-5. Sharing the work
- The plan may name members as makers, because they are in the staff list. The report prompt tells the planner to give work to the specialist and not to the head when there is one.
- In a project round, a head that is the maker may divide its task into at most 4 parts and give each to a member of its own department. The parts run at the same time within the existing limit of 3 rounds. The head gets all results and hands in one result, for which it answers.
- Parts belong to the approved task: same budget, same project limits, read-only tools, no parts of parts, no outside steps. They are listed under the task on the status card. This keeps the rule that nothing outside the approved plan starts.
- A part that fails or gets stuck goes back to the head, who does it itself. It never makes the whole project stuck.
- Outside projects a head keeps using `task_create` for its members.

### S-6. QA lenses
- Four reviewers, each with a written checklist kept in the repository and reviewed by humans:
  1. **Facts and sources:** each claim has a source, the source says it, and it is current.
  2. **Figures and money:** sums, units, VAT, assumptions, the same number everywhere.
  3. **Security, privacy and law:** personal data, contracts, licences, promises the company cannot keep.
  4. **User's view:** can the real reader use it, is anything missing, is it clear in Thai.
- Qin stays the QA lead for software and speaks for the QA group in chat.
- The existing check (is every part of "Done when" met) stays and runs first. When it accepts, the lenses run at the same time.
- **The host chooses the lenses, not the maker.** Facts and the user's view always run. Figures runs when the task or the result contains amounts or calculations. Security and law runs when it touches personal data, contracts, access or customers. The plan may add a lens and never remove one.
- A reviewer can search, open the sources named in the result, and calculate. It cannot write.
- Each reviewer returns a list of findings, each with the place, what is wrong, and how it was checked, marked as **must fix** or **suggestion**. Only a must-fix finding sends the work back. Style alone is never one.
- All must-fix findings of one pass go back together as **one** return, so four reviewers do not use up the two returns. In the next pass only the lenses that objected run again, and they check their own findings first.
- The task is `done` when every chosen lens accepts. The maker is never its own reviewer.
- After the last return the task is `stuck` as today, and the card shows what is still open. A lens that cannot run (error, unavailable) is retried and then shown as "not checked"; it is never counted as accepted in silence.

### S-7. Cost
- The report estimates the checks as their own line, from the number of tasks and lenses and past cost, and shows it before the owner approves. Without enough past data it says so.
- Requests for members, profiles, parts and lenses made inside a project count in that project's budget.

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
- Tables for profiles, requests, parts, lens results and findings; retention; the migration.
- Tool names and schemas, error codes, exact card and message texts (Thai and English).
- The exact rule by which the host chooses the lenses, with Thai and English examples.
- The trust state of each new run, and the full list of writers of each trusted field.
- Each new automatic start on cancel, restart, cost gate and orphan (rule of 2026-12-26).
- How parts and lenses share the 3 round slots so that two projects cannot block each other.
- Length limits with Thai text at the limit.
- Whether the four reviewers are personas or lens files run by existing personas; the owner must see their names on the card either way.
