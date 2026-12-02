"""image_generate tool (spec 3.4, 10.2.4). Fixed error strings only; never logs the prompt."""
from core.interfaces import ProviderError, ToolContext, ToolResult, ToolSpec, Usage
from core.provider.registry import parse_model

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["prompt"],
    "properties": {"prompt": {"type": "string", "minLength": 1, "maxLength": 2000},
                   "aspect": {"enum": ["1:1", "16:9", "9:16"]}},
}


def make_image_generate(app) -> ToolSpec:
    async def handler(ctx: ToolContext, a: dict) -> ToolResult:
        prov, model = parse_model(app.config.image_model) if "/" in app.config.image_model else ("google", app.config.image_model)
        ad = app.providers.get(prov)  # IMAGE_MODEL is '<provider>/<id>' in .env; the API wants the bare id
        if ad is None:
            return ToolResult(ok=False, error="image_failed")
        try:
            data = await ad.generate_image(model=model, prompt=a["prompt"], aspect=a.get("aspect", "1:1"),
                                           timeout_s=90.0)
        except ProviderError:  # transport error before any response: nothing recorded
            return ToolResult(ok=False, error="image_failed")
        # a response arrived (even a safety block): it is billed
        await app.budget.record(ctx.agent.id, "google", model, Usage(), "image", units=1, ref=ctx.run_id)
        if data is None:
            return ToolResult(ok=False, error="image_blocked")
        mid = await ctx.sink.send_file("image.png", data)
        return ToolResult(ok=True, data={"message_id": mid})

    return ToolSpec(name="image_generate", description=(
        "Generate an image from a text prompt and post it as an attachment. aspect: 1:1, 16:9 or 9:16."),
        parameters=SCHEMA, handler=handler, timeout_s=90.0)


def init(ctx) -> None:
    ctx.tools.register(make_image_generate(ctx))
