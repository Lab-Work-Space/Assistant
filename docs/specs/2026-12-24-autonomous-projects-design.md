# Autonomous projects — design (TASK-094)

Owner request 2026-12-24 (translated): the system works by itself and does not stop until the project is finished; it handles several tasks at once; after the meeting it writes a report, divided into chapters, that says what the project does, how it is structured and the other information; the work must be sent to the owner to read before any real work starts. Owner decisions 2026-12-24: (1) the report and an approval card come **after every brainstorm**, by themselves; (2) a step whose effect leaves the team waits for the owner at that step only, and the other tasks go on (option A below).

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions (D-1 starting, D-2 the report, D-3 the approval gate, D-4 the runner, D-5 one task, D-6 outside steps, D-7 code tasks, D-8 money and loop limits, D-9 closing, D-10 Discord, D-11 switches) · Constraints · Owner prerequisites · Left to the sa spec

## Facts (2026-12-24, master d9f101a)
- A bot task (`task_create`) is **one** engine run: at most `AGENT_RUN_TIMEOUT_S` (180 s) and `AGENT_MAX_TOOL_ROUNDS` (8). Nobody continues it, and nothing recovers an `in_progress` task after a restart (`core/tasks/service.py`). The live `tasks` table is empty: the feature has not been used in production.
- A meeting (`core/tasks/brainstorm.py`) ends with one summary post of at most 3000 characters. Its "Decisions and next steps" start nothing.
- Meeting turns start tainted and cannot call `task_create` (loop guard, G061-06d). A tainted run may not write through MCP (`core/mcp/gateway.py`, RT-B-02) and may not start a code task (G2T089-03).
- Only `irreversible` MCP calls make an approval card today; `write` calls run without one. The approval service stores the exact arguments and the host replays them after approval.
- Host-side writes that no model can call already exist: `Gateway.drive_host` (library files to Drive, exact key sets, two root folders) and `CodeService.start_grow`.
- `/gap build` is the precedent for "a Founder reads the exact text, then that exact text runs": the card carries a hash, and a changed text shows the card again.
- `AGENT_MAX_CONCURRENCY` is 4 engine runs. `JOB_MAX_CONCURRENCY` is 1 (memory on the 3.9 GB host), so code work is one at a time.
- The daily spend ceiling (`spend.daily_ceiling_cents`, $30) refuses only new human requests from non-Founders. When spend in the last 10 minutes passes $10, the loop guard pauses **all** agent work and cancels running worker jobs, until a human runs `/loop resume` or the bot restarts (`core/budget/loop.py`).
- `usage_events.ref` holds the run id; there is no per-project cost today.
- MCP writes work in practice only for Praw: other personas need to be head of a mapped department and have a scope, and every department scope in `mcp/access.toml` is empty, also on the VPS. Code tasks accept only Praw or DEV.
- A run may open a web page only when its URL is in the human's message, or came from a search in a run a human started (`url_not_in_chat`). Other runs can search but not open the results.
- Approval cards expire (24 h by default) and each persona may make 10 requests a day.
- No tool sends email or messages to customers.

## Intent
The owner gives a goal once. The team discusses it, writes a report the owner can read and judge, and after one approval carries the work through to the end without being pushed, telling the owner only when a step needs them, when something is stuck, and when it is finished. Before this, the owner had to start each round by hand and have the results of three meetings merged into a document by someone else.

## Goals
- Every brainstorm that ends normally is followed by a chaptered report and an approval card, with no extra command.
- No project work starts before a Founder approves that report.
- After approval the project runs to its end by itself: unfinished tasks are continued, tasks that do not depend on each other run at the same time, and a restart or deploy does not lose the project.
- Work that waits for the owner does not hold up work that does not.
- The owner can see at any time what is done, running, waiting and spent, and can pause or cancel.
- Every project ends with a result report that links every deliverable.

## Non-goals
- Sending to customers, paying, publishing or merging without a human.
- Merging the bot's own PRs or changing the self-change tiers (TASK-088/089 unchanged). A project never starts a `target="self"` task.
- More than one code job at a time, or a larger VPS plan.
- Replanning a running project by the bot. Only a Founder changes a running plan (D-3).
- A web page for projects. Discord and the report document are the surfaces.
- Replacing `task_create`; single delegated tasks stay as they are.

## Anti-goals (failure even if it works)
- Work starts from text the owner did not see.
- Text from the web, a file or a meeting steers a write outside the project.
- A project burns money in a loop, or runs past the budget the owner approved.
- The bot reports a task as done when the result does not meet its criterion.
- Projects make the bot slow to answer people.

## Approaches
- **A. A host-side runner over the existing engine — chosen by the owner (offered 2026-12-24, option A for outside steps).** The plan is data in the database. Python code, not a model, decides what runs next; personas do the work in short engine rounds. It survives restarts, its limits are certain, and it reuses the engine, budget, approvals and Drive code. Cost: a new module and tables.
- **B. Praw runs the project as a model.** Praw is called on a timer, reads the state and calls `task_create`. Less code, but a model decides when the project is finished, forgets state between runs, and starts work from tainted text, which the current rules refuse. Rejected.
- **C. One long worker job per project.** A coding-agent worker does the whole project. Strong for code, but there is one worker slot, a 60-minute job limit, no personas and nothing visible in Discord while it runs. Rejected; it stays the tool for code tasks inside a project (D-7).
- For outside steps the owner chose **"wait for me at that step only"** over "approve them in advance in the report", because a mistake would leave the team before anyone saw it.

## Decisions

### D-1. Starting a project
- **Every brainstorm that closes normally** (`owner_ended`, `turn_limit`, or ended by a human with `/huddle end`) goes straight to D-2 after its summary. There is no separate start command: people start a brainstorm as they do today. (Owner decision 2026-12-24.)
- A brainstorm that ended by `error`, `restart`, the global pause or a cancel makes no report. Its closing post gets a **Make report** button (Founder only).
- When the discussion produced nothing to do, the report is still made and posted, but without tasks and without an **Approve** button, so no project starts.
- Going on with a closed brainstorm in the same thread makes a **new version** of that thread's report when it closes again. A card still waiting is replaced. If the project is already running, the new version is handled like `/project revise` (D-3).
- Anyone who may start a brainstorm today can cause a report. Only a Founder can approve it.

### D-2. The report
- After the summary, the host asks the meeting owner's persona for the report as structured data. The host checks it and renders the document. Chapters, in this order, in the language of the topic:
  1. What this project does, for whom, and why
  2. Structure: the parts and how they fit together
  3. What the meeting decided, and what it did not agree on
  4. Tasks: number, what is made, who does it, what it waits for, how we know it is done, whether it has an outside step
  5. Order of work, and what runs at the same time
  6. Budget and time
  7. Risks, and what we do about each
  8. What we do not know yet
  9. What "finished" means for the whole project
  10. Sources used
- Chapters 4, 5 and 6 are rendered by the host **from the same data the runner executes**. What the owner reads is what runs.
- The host refuses a plan with an unknown persona, a cycle, a task without a done-criterion, or more than 20 tasks. The model gets the error text and two more tries; after that the project stops as `report_failed` and says so in the thread.
- Facts the meeting did not settle go into chapter 8. The report prompt forbids invented figures.
- The report is saved as a Google Doc in the project's own folder under the Founder library root, written by the host. If Drive is down, the same report is posted as a file in the thread, and the gate works the same way.

### D-3. The approval gate
- The meeting thread gets a card that mentions the approver role: topic, number of tasks, budget, outside steps, a link to the report, the version and its hash. Buttons: **Approve**, **Ask for changes**, **Cancel**. Founder only, checked with `is_owner` at click time.
- **Approve** freezes that version. The runner reads only the frozen rows in the database; later edits to the Google Doc change nothing, and the report says so on its first page.
- **Ask for changes** opens a form with two fields: what to change, and the budget in USD. The persona writes a new version from the old one and the owner's words, and a new card replaces the old one. An old card's buttons no longer work.
- **Changing a running project:** `/project revise` pauses the project, takes the owner's words and makes a new report version, with the same card. Tasks that are `done` keep their results and are shown as done; every other task is replaced by the new plan. Open owner cards of replaced tasks close, open PRs stay and are listed. Until the new version is approved nothing runs; **Keep the old plan** resumes it unchanged. Cost already spent counts toward the new budget. (Builder check, main-thread call.)
- Nothing times out. A project waits for approval as long as it takes, with one reminder after 24 hours.
- A Founder approval of the full visible text is what makes the task text trusted (same rule as `/gap build`). Meeting text that is not in the approved version never starts anything.

### D-4. The runner
- An in-process loop, like `GrowRunner`. It picks tasks whose dependencies are done and runs them. No model chooses.
- At most **3** task rounds run at the same time over all projects, so one of the four engine slots stays out of reach of projects. At most **2** projects are active; a third approved project waits in line.
- States of a task: `waiting` (dependency), `ready`, `running`, `reviewing`, `waiting_owner`, `done`, `skipped`, `stuck`, `cancelled`. States of a project: `reporting`, `awaiting_approval`, `active`, `paused`, `finished`, `cancelled`, `report_failed`.
- All state is in the database. After a restart a round that was cut off runs again from the last saved note. Deploys do **not** wait for projects (a project can last days); the 40 s drain covers a round that is almost finished.
- A project is `finished` when every task is `done` or `skipped`. When nothing can move (all that is left is `stuck` or `waiting_owner`, or waits for such a task), the project stays `active` and the owner gets one message that lists exactly what is needed, repeated once a day.

### D-5. One task
- A task is a series of **rounds**. Each round is one engine run (new trigger `project_task`) with: the frozen task text, the done-criterion, the persona's own last note, and the results of the tasks it depends on (wrapped as untrusted).
- A round ends with one tool call, `project_step`: `continue` with a note, `done` with the result, or `need_owner` with a question. A round without the call counts as `continue`.
- **Tools in a round:** the persona's own reading tools, search, knowledge and calculation. `task_create`, `brainstorm_start`, `code_task`, `artifact_request`, `reminder` and every other tool that starts work or writes are not offered, so nothing outside the approved plan can start. (Builder check, main-thread call.)
- **Web pages:** a round may open the URLs written in the approved task text and the URLs its own searches return, the same rule as for a human's question today. Without this, research tasks could not read a page. URLs found inside pages stay refused. (Builder check, main-thread call; Gate 1 reviews it.)
- The result is text with a title. The **host** saves it as a document in the project folder, so a round that read the web can still deliver its result without write access to anything else. Tables go inside the document. (Main-thread call: documents only in the first version, apart from code.)
- **Check before done:** the project's owner persona reads the result against the done-criterion in a separate round and accepts it or returns it with reasons. When the owner persona made the result, the task's plan names another persona to check it. After 2 returns the task is `stuck`.
- **No progress:** 3 rounds in a row with no new result text and a near-identical note, or 12 rounds in total, make the task `stuck`. The owner gets the reason and three buttons: **Try again** (with an optional hint), **Skip** (tasks that depend on it are skipped too), **Cancel project**.

### D-6. Outside steps
- A project round never writes to a company system. When a task needs it, the persona **proposes** the call (`project_step` with service, tool and arguments). The host checks it against the tool policy and shows a Founder a card with the full arguments (as a file when they are long). Only that task waits; the others go on.
- After **Approve** the host makes exactly that call **as Praw**, because no other persona can write today. The card and the audit row name the persona that asked. No department scope is opened. (Builder check, main-thread call.)
- After **Reject**, with an optional reason, the task gets one round to find another way. A second rejection makes the task `stuck`.
- These cards do not expire and do not use the persona's daily approval quota, because a project may wait for days. The host checks the call again when the button is pressed. A project may make at most 20 such cards.
- This narrows RT-B-02 for projects only: today a run that has read outside content may not write **at all**, not even with a card. Here it still may not write, but it may **ask**, because a Founder sees the full arguments first. `settings`, `payment` and `blocked` calls stay refused, and the card says when the request comes from a run that read outside content.
- Steps no tool can do (send to a customer, pay, sign) are written in the plan as owner steps. The bot prepares the text or file and posts it with a **Done** button.
- `need_owner` questions work the same way: one post, one answer in the thread, the task goes on.
- A missing small tool is built by the bot itself (`need_tool`, owner 2026-12-25): other tasks go on meanwhile, and this task goes on when the tool is live or after 6 hours without it.

### D-7. Code tasks
- A plan task may be of type `code` and names one repository. When it is ready, the host starts the existing code task itself (a new host-only entry next to `start_grow`, run as Praw), with the frozen text as its goal.
- If the goal needs results of earlier tasks, the host builds the longer goal and shows it on a card first, because that text is new to the owner and leaves the team with the push.
- The task is `done` when its PR is **merged by a human**. Until then it is `waiting_owner`, and only tasks that depend on it wait. Red CI is followed up at most twice, then `stuck`. A PR closed without a merge also makes it `stuck`. Following merge and CI state of company repositories is new work; the current watcher covers only the bot's own repository.
- Code tasks for the same repository run one after the other, each after the previous merge.

### D-8. Money and loop limits
- The budget is the number the owner typed under **Ask for changes**, or else the setting `projects.default_budget_usd` (seeded $20, below the daily ceiling). The report shows it next to a host-made estimate (rounds and code jobs times the average cost of past ones, once there are some), never a figure the model made up. The approval covers it. (Builder check, main-thread call.) The host adds up the cost of the report, all rounds, checks and code jobs of the project.
- At 80 % the thread gets one notice. At 100 % no new round starts and the owner gets **Add budget** and **Cancel project**.
- Project rounds also stop while the daily ceiling is reached and continue the next day. The loop guard stays as it is. To keep projects from setting it off, no new round starts while spend in the last 10 minutes is above half of its limit; rounds start again by themselves when it drops. If the guard still trips, projects wait for `/loop resume` like everything else.
- The money limits stop **new** rounds; a round in progress is allowed to end, so a project can pass its budget by the cost of the rounds that are running.

### D-9. Closing
- When the last task is done, the owner persona writes the result report: what was made with links, which done-criteria were met, what was skipped and why, actual against planned cost, and what is left for a human. It is saved next to the first report and posted in the thread. The project is `finished`.

### D-10. Discord
- One status card per project, edited in place: each task with its state, the cost so far and what waits for the owner. New messages only for: approval needed, owner needed, stuck, budget, finished.
- `/project list`, `/project show`, `/project revise`, `/project pause`, `/project resume`, `/project cancel` (Founder only). Pause lets running rounds end and starts no new ones. Cancel also stops a running code job; documents and open PRs stay.
- Everything of a project is posted in its one thread, with the task number in front (owner, 2026-12-25; before that each task had its own thread).

### D-11. Switches
- `projects.enabled` is seeded **off**. Only a Founder turns it on. Off means no reports after brainstorms and no new rounds; state is kept.

## Constraints
- One bot process, SQLite, 1 CPU, 3.9 GB RAM. Rounds wait on the network and need no new worker process. No new dependency.
- The repository is public: project text, names and private repository names never go into logs, PRs to this repository or docs.
- Logs carry ids, states and counts only.
- Existing rules stay: persona tool lists, department scopes, masking, untrusted wrapping, untainted-only code requests.
- Database change by a new migration; a normal deploy cannot carry it, so the first release is a manual install.

## Owner prerequisites
- Read and approve this design.
- After release: turn on `projects.enabled`, then run one small brainstorm through to the end as the live test.

## Left to the sa spec
- Tables, indexes, retention, and how per-project cost is recorded and summed.
- JSON schema of the plan, the exact card and message texts (Thai and English), error codes.
- The near-identical rule for notes, and how it relates to the loop guard's repeat rule.
- The trust state of rounds, and how `project_step` results are marked.
- How the host writes a Google Doc (extend `drive_host` or convert an uploaded file).
- How approval cards of a project return their outcome to the waiting task.
- Tests: restart in each state, two projects at once, budget stop, double click on Approve, an old card, a plan with a cycle, a tainted round that tries to write, cancel during a code job.

## Builder check (2026-12-24)
A fresh reviewer read this design as the builder, against the code at d9f101a. The Facts held. Its six questions, all settled as main-thread calls for the owner to check:
- Who can carry out an outside step: the host, as Praw, after a Founder's approval (D-6).
- Which tools and web pages a round may use (D-5).
- The loop guard's pause has no timed end: projects slow down before it trips (D-8).
- Expiry, quota and rejection of outside-step cards (D-6).
- Changing a running project: `/project revise` (D-3).
- Where the budget comes from (D-8).

After the check the owner replaced the separate `/project start` command with a report after every brainstorm (D-1).
