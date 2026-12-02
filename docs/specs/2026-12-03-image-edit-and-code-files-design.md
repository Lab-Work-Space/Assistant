# Image edit from a reference and code as files — design (TASK-080)

Owner request 2026-12-03: "ให้ Gen รูปส่งมาเลยได้ไหม อย่างล่าสุดที่คุยกับพราว ส่ง code svg แบบแยกไฟล์มาอีก" — when asked for an image (e.g. a logo, or a fix to a logo the owner attached), the persona should generate the image and post it; SVG or other code should arrive as a separate file, not pasted into chat.

## Contents
- Incident · Intent · Decisions · Constraints · Non-goals · Left to the sa spec

## Incident (owner DM with Praw, 2026-12-02 23:37-23:40 local)
- The owner attached a draft logo and asked Praw to fix it. image_generate was broken at that time (fixed in e926e79: IMAGE_MODEL prefix), and it is text-only, so Praw could not edit from the reference.
- Praw instead pasted ~2k tokens of hand-written SVG into chat, split over three Discord messages, and told the owner to copy it into Notepad. The SVG did not match the reference. Praw then said it cannot edit images at all.

## Intent
Image requests end with an image in the channel; edits start from the image the human sent; code artifacts (SVG, HTML, JSON, CSV, Python ...) arrive as one downloadable file.

## Decisions
- D1 image_generate gains an optional reference image: one image attachment of the current human message (or a Discord image preview already offered to the run, same sources analysis_image accepts). The adapter sends the reference bytes plus the prompt to the image model (Gemini flash-image supports image+text input). Reuse the existing attachment fetch and image normalisation used by analysis_image (core/tools_builtin imgconv, net fetch) rather than a second path.
- D2 A new agent tool posts text content as a file attachment (e.g. `file_send`: filename stem, extension from a fixed allowlist such as svg, html, css, js, ts, py, json, csv, md, txt, xml, yaml; UTF-8 content with a size cap). The file is posted to the run's chat via the sink, like image_generate / doc_create do.
- D3 Prompt guidance (personas that can use these tools): an image or logo request -> image_generate (with the reference when the human attached one), post the result, offer tweaks; SVG/code requests -> send as a file with D2 and give at most a short summary in chat; never paste long code blocks into chat.
- D4 Billing: an edit is billed like a generation (one image unit) through the existing budget path.

## Constraints
- Same access as today: whoever may use image_generate may use the reference; D2 follows the normal access/catalog rules (tools/access.toml); decide core vs catalog by expected use.
- Taint: a reference image is untrusted input; the security gate decides whether image_generate with a reference is allowed in a tainted run (today attachments make the run tainted) — the owner's main use case is exactly "edit the image I attached".
- SVG and HTML files can carry scripts; they are posted as attachments only, never rendered by the bot. Gate 1 decides any sanitising.
- No new dependency.

## Non-goals
- Rasterising SVG to PNG, vector tracing of raster images, multi-image compositing, inpainting masks.

## Left to the sa spec
- Exact schemas, which reference sources are allowed and how they are named in the schema, size caps, extension allowlist, filename sanitising, error tokens, taint rule, access rows, prompt text placement (fragment vs persona), tests, live probe plan.
